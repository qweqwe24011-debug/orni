use std::{
    io,
    time::{Duration, Instant},
};

use anyhow::{Context, Result, bail, ensure};
use futures_util::TryStreamExt;
use reqwest::{RequestBuilder, Response, StatusCode, Url};
use serde_json::{Value, json};
use tokio::io::{AsyncBufRead, AsyncBufReadExt, BufReader};
use tokio_util::io::StreamReader;

use crate::storage::{Message, Settings, Stats, var_or};

const SYSTEM_PROMPT: &str = "Ты — Орнит, локальный голосовой ассистент. Отвечай на языке пользователя. \
    В этой версии тебе не переданы инструменты и доступ к устройствам. Не утверждай, что выполнил действие.";
const RESPONSE_TIMEOUT: Duration = Duration::from_secs(600);
const LIST_TIMEOUT: Duration = Duration::from_secs(8);

#[derive(Clone)]
pub struct Client {
    http: reqwest::Client,
    ollama: [String; 2],
}

pub enum Delta {
    Answer(String),
    Thought(String),
}

#[derive(Default)]
pub struct Summary {
    pub context_used: u64,
    pub stats: Stats,
}

enum RequestError {
    Network,
    Status(StatusCode),
    ThinkUnsupported,
    Invalid(String),
}

impl RequestError {
    fn message(&self) -> String {
        match self {
            Self::Network => "Нет ответа от модели. Проверьте соединение и настройки.".into(),
            Self::Status(code) => format!("Сервер модели ответил HTTP {code}"),
            Self::ThinkUnsupported => "Модель не поддерживает режим размышлений".into(),
            Self::Invalid(message) => message.clone(),
        }
    }

    fn retryable(&self) -> bool {
        match self {
            Self::Network => true,
            Self::Status(code) => code.is_server_error() || *code == StatusCode::TOO_MANY_REQUESTS,
            _ => false,
        }
    }
}

impl Client {
    pub fn new() -> Result<Self> {
        let http = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(4))
            .timeout(RESPONSE_TIMEOUT)
            .redirect(reqwest::redirect::Policy::none())
            .build()?;
        Ok(Self {
            http,
            ollama: [
                var_or("OLLAMA_URL", "http://127.0.0.1:11434"),
                var_or("LOCAL_OLLAMA_URL", "http://127.0.0.1:11435"),
            ],
        })
    }

    pub async fn chat(
        &self,
        settings: &Settings,
        messages: &[Message],
        mut publish: impl FnMut(Delta),
    ) -> Result<Summary> {
        let external = settings.model.starts_with("api:");
        let model = settings
            .model
            .strip_prefix("api:")
            .unwrap_or(&settings.model)
            .trim();
        ensure!(!model.is_empty(), "Выберите модель");
        let servers = if external {
            std::slice::from_ref(&settings.api_base_url)
        } else {
            &self.ollama[..]
        };
        let mut history = vec![json!({"role": "system", "content": SYSTEM_PROMPT})];
        history.extend(messages.iter().map(|message| {
            json!({
                "role": message.role,
                "content": message.content
            })
        }));
        let mut last_error = RequestError::Network;
        for (index, base) in servers.iter().enumerate() {
            if index > 0 && base == &servers[0] {
                break;
            }
            let url = endpoint(
                base,
                if external {
                    "chat/completions"
                } else {
                    "api/chat"
                },
            )?;
            let mut think = settings.think;
            for attempt in 0..2 {
                let (request, start) = if external {
                    (
                        authorize(self.http.post(url.clone()), &settings.api_key)
                            .header("Accept", "text/event-stream")
                            .json(&json!({"model": model, "messages": history, "stream": true})),
                        Instant::now(),
                    )
                } else {
                    (
                        self.http.post(url.clone()).json(&json!({
                            "model": model, "messages": history, "stream": true, "think": think,
                            "options": {"num_ctx": settings.num_ctx},
                        })),
                        Instant::now(),
                    )
                };
                let result = async {
                    let response = checked(request, !external && think).await?;
                    read_chat(response, external, &mut publish, start).await
                }
                .await;
                match result {
                    Ok(summary) => return Ok(summary),
                    Err(RequestError::ThinkUnsupported) if attempt == 0 => {
                        think = false;
                    }
                    Err(error) if error.retryable() && attempt == 0 => {
                        last_error = error;
                        tokio::time::sleep(Duration::from_millis(300)).await;
                    }
                    Err(error) => {
                        last_error = error;
                        break;
                    }
                }
            }
            if !last_error.retryable()
                && !matches!(last_error, RequestError::Status(StatusCode::NOT_FOUND))
            {
                break;
            }
        }
        bail!("{}", last_error.message())
    }

    pub async fn local_models(&self) -> Result<Vec<String>> {
        let (system, local) = tokio::join!(self.tags(&self.ollama[0]), self.tags(&self.ollama[1]));
        match (system, local) {
            (Ok(mut system), Ok(local)) => {
                system.extend(local);
                system.sort_unstable();
                system.dedup();
                Ok(system)
            }
            (Ok(models), Err(_)) | (Err(_), Ok(models)) => Ok(models),
            (Err(error), Err(_)) => Err(error),
        }
    }

    async fn tags(&self, base: &str) -> Result<Vec<String>> {
        let request = self
            .http
            .get(endpoint(base, "api/tags")?)
            .timeout(LIST_TIMEOUT);
        response_names(request, "models", "name").await
    }

    pub async fn api_models(&self, settings: &Settings) -> Result<Vec<String>> {
        let url = endpoint(&settings.api_base_url, "models")?;
        let request = authorize(self.http.get(url), &settings.api_key).timeout(LIST_TIMEOUT);
        response_names(request, "data", "id").await
    }

    pub async fn pull(&self, model: &str) -> Result<()> {
        let request = self
            .http
            .post(endpoint(&self.ollama[0], "api/pull")?)
            .timeout(Duration::from_secs(3600))
            .json(&json!({"model": model, "stream": false}));
        let response = checked(request, false)
            .await
            .map_err(|error| anyhow::anyhow!("{}", error.message()))?;
        let value: Value = response
            .json()
            .await
            .map_err(|_| anyhow::anyhow!("Некорректный ответ Ollama"))?;
        ensure!(
            value["status"] == "success",
            "Ollama не подтвердила загрузку модели"
        );
        Ok(())
    }

    pub async fn delete(&self, model: &str) -> Result<()> {
        let mut last_error = RequestError::Status(StatusCode::NOT_FOUND);
        for base in &self.ollama {
            let url = endpoint(base, "api/delete")?;
            let request = self.http.delete(url).json(&json!({"model": model}));
            match checked(request, false).await {
                Ok(_) => return Ok(()),
                Err(
                    error @ (RequestError::Network | RequestError::Status(StatusCode::NOT_FOUND)),
                ) => {
                    last_error = error;
                }
                Err(error) => bail!("{}", error.message()),
            }
        }
        bail!("{}", last_error.message())
    }
}

pub fn endpoint(base: &str, path: &str) -> Result<Url> {
    let base = base.trim().trim_end_matches('/');
    let root =
        Url::parse(base).map_err(|_| anyhow::anyhow!("Укажите корректный URL сервера модели"))?;
    ensure!(
        matches!(root.scheme(), "http" | "https")
            && root.has_host()
            && root.username().is_empty()
            && root.password().is_none()
            && root.query().is_none()
            && root.fragment().is_none(),
        "URL сервера модели должен начинаться с http:// или https:// и не содержать пароль, параметры или фрагмент"
    );
    Url::parse(&format!("{base}/{path}")).context("Не удалось создать адрес модели")
}

fn authorize(request: RequestBuilder, key: &str) -> RequestBuilder {
    if key.trim().is_empty() {
        request
    } else {
        request.bearer_auth(key.trim())
    }
}

async fn checked(
    request: RequestBuilder,
    detect_think: bool,
) -> std::result::Result<Response, RequestError> {
    let response = request.send().await.map_err(|_| RequestError::Network)?;
    let status = response.status();
    if status.is_success() {
        return Ok(response);
    }
    if detect_think && status == StatusCode::BAD_REQUEST {
        let response = response.json::<Value>().await.unwrap_or_default();
        if response["error"].as_str().is_some_and(|value| {
            let value = value.to_lowercase();
            value.contains("think") && value.contains("support")
        }) {
            return Err(RequestError::ThinkUnsupported);
        }
    }
    Err(RequestError::Status(status))
}

async fn response_names(request: RequestBuilder, field: &str, name: &str) -> Result<Vec<String>> {
    let response = checked(request, false)
        .await
        .map_err(|error| anyhow::anyhow!("{}", error.message()))?;
    let data = response
        .json::<Value>()
        .await
        .map_err(|_| anyhow::anyhow!("Некорректный список моделей"))?;
    let mut names: Vec<_> = data[field]
        .as_array()
        .context("Сервер не вернул список моделей")?
        .iter()
        .filter_map(|entry| entry[name].as_str().map(str::to_owned))
        .collect();
    names.sort_unstable();
    names.dedup();
    Ok(names)
}

async fn read_chat(
    response: Response,
    external: bool,
    publish: &mut impl FnMut(Delta),
    start: Instant,
) -> std::result::Result<Summary, RequestError> {
    let stream = StreamReader::new(
        response
            .bytes_stream()
            .map_err(|_| io::Error::other("HTTP")),
    );
    let reader = BufReader::new(stream);
    let mut summary = Summary::default();
    let mut emitted = false;
    let mut answer = false;
    read_frames(reader, external, |frame| {
        if frame.get("error").is_some_and(|error| !error.is_null()) {
            bail!("Сервер не смог завершить ответ модели");
        }
        let message = if external {
            &frame["choices"][0]["delta"]
        } else {
            &frame["message"]
        };
        let thought = if external {
            &message["reasoning_content"]
        } else {
            &message["thinking"]
        };
        if let Some(text) = thought.as_str().filter(|text| !text.is_empty()) {
            emitted = true;
            publish(Delta::Thought(text.to_owned()));
        }
        if let Some(text) = message["content"].as_str().filter(|text| !text.is_empty()) {
            emitted = true;
            answer = true;
            publish(Delta::Answer(text.to_owned()));
        }
        if external {
            summary.context_used = frame["usage"]["total_tokens"]
                .as_u64()
                .unwrap_or(summary.context_used);
            summary.stats.eval_count = frame["usage"]["completion_tokens"]
                .as_u64()
                .or(summary.stats.eval_count);
        } else if frame["done"] == true {
            summary.stats.eval_count = frame["eval_count"].as_u64();
            summary.context_used = frame["prompt_eval_count"].as_u64().unwrap_or(0)
                + summary.stats.eval_count.unwrap_or(0);
            if let Some(duration) = frame["eval_duration"]
                .as_u64()
                .filter(|duration| *duration > 0)
            {
                summary.stats.tok_per_s = summary
                    .stats
                    .eval_count
                    .map(|count| count as f64 * 1e9 / duration as f64);
            }
        }
        Ok(())
    })
    .await
    .map_err(|error| {
        if !emitted && error.is::<io::Error>() {
            RequestError::Network
        } else {
            RequestError::Invalid(error.to_string())
        }
    })?;
    if !answer {
        return Err(RequestError::Invalid(
            "Модель не вернула текст ответа".into(),
        ));
    }
    summary.stats.elapsed_s = Some(start.elapsed().as_secs_f64());
    Ok(summary)
}

async fn read_frames(
    reader: impl AsyncBufRead + Unpin,
    sse: bool,
    mut frame: impl FnMut(Value) -> Result<()>,
) -> Result<()> {
    let mut lines = reader.lines();
    let mut event = String::new();
    let mut finished = false;
    while let Some(line) = lines.next_line().await? {
        if sse {
            if let Some(data) = line.strip_prefix("data:") {
                if !event.is_empty() {
                    event.push('\n');
                }
                event.push_str(data.strip_prefix(' ').unwrap_or(data));
            }
            if !line.is_empty() || event.is_empty() {
                continue;
            }
            if event.trim() == "[DONE]" {
                return Ok(());
            }
        } else {
            if line.trim().is_empty() {
                continue;
            }
            event = line;
        }
        let value = parse_frame(&event)?;
        event.clear();
        finished |= value["done"] == true || value["choices"][0]["finish_reason"].is_string();
        frame(value)?;
        if finished && !sse {
            return Ok(());
        }
    }
    if sse && !event.is_empty() {
        if event.trim() == "[DONE]" {
            return Ok(());
        }
        let value = parse_frame(&event)?;
        finished |= value["choices"][0]["finish_reason"].is_string();
        frame(value)?;
    }
    ensure!(finished, "Соединение прервано до конца ответа");
    Ok(())
}

fn parse_frame(line: &str) -> Result<Value> {
    serde_json::from_str(line).map_err(|_| anyhow::anyhow!("Сервер вернул неверный формат ответа"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn parses_ollama_ndjson_and_provider_sse() {
        let mut frames = Vec::new();
        let ndjson = "{\"message\":{\"content\":\"Привет\"}}\r\n{\"done\":true}\n";
        read_frames(ndjson.as_bytes(), false, |value| {
            frames.push(value);
            Ok(())
        })
        .await
        .unwrap();
        assert_eq!(frames.len(), 2);
        assert_eq!(frames[0]["message"]["content"], "Привет");

        frames.clear();
        let sse = ": ping\r\n\r\ndata: {\"choices\":\r\ndata: [{\"delta\":{\"content\":\"Да\"}}]}\r\n\r\ndata: [DONE]\r\n\r\n";
        read_frames(sse.as_bytes(), true, |value| {
            frames.push(value);
            Ok(())
        })
        .await
        .unwrap();
        assert_eq!(frames.len(), 1);
        assert_eq!(frames[0]["choices"][0]["delta"]["content"], "Да");
        assert!(
            read_frames(b"{\"done\":false}\n".as_slice(), false, |_| Ok(()))
                .await
                .is_err()
        );
    }

    #[test]
    fn keeps_base_path_and_rejects_credentials() {
        assert_eq!(
            endpoint("https://example.test/v1/", "models")
                .unwrap()
                .path(),
            "/v1/models"
        );
        assert!(endpoint("https://user:key@example.test/", "models").is_err());
    }
}
