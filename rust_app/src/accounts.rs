use std::{
    collections::BTreeMap,
    fs, io,
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use anyhow::{Context, Result, bail, ensure};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use futures_util::TryStreamExt;
use gio::{AppInfo, AppLaunchContext};
use reqwest::{RequestBuilder, Url};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::{TcpListener, TcpStream},
    time::{sleep, timeout},
};
use tokio_util::sync::CancellationToken;

use crate::{
    desktop::{decode, schema},
    storage::{read_json, write_json},
};

mod yandex_music;

pub use yandex_music::{MusicCode, MusicProfile};

const LOOPBACK: &str = "http://127.0.0.1:8766/oauth/callback";
const VK_REDIRECT: &str = "http://localhost";
const SESSION_TIME: Duration = Duration::from_secs(180);
const RESPONSE_LIMIT: usize = 1024 * 1024;

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Provider {
    Google,
    Github,
    Yandex,
    Vk,
}

impl Provider {
    pub const ALL: [Self; 4] = [Self::Google, Self::Github, Self::Yandex, Self::Vk];

    pub fn name(self) -> &'static str {
        match self {
            Self::Google => "Google / YouTube",
            Self::Github => "GitHub",
            Self::Yandex => "Яндекс ID",
            Self::Vk => "VK ID",
        }
    }

    pub fn developer_url(self) -> &'static str {
        match self {
            Self::Google => "https://console.cloud.google.com/apis/credentials",
            Self::Github => "https://github.com/settings/developers",
            Self::Yandex => "https://oauth.yandex.ru/client/new/",
            Self::Vk => "https://id.vk.ru/business/go",
        }
    }

    pub fn redirect(self) -> &'static str {
        if self == Self::Vk {
            VK_REDIRECT
        } else {
            LOOPBACK
        }
    }

    pub fn needs_secret(self) -> bool {
        matches!(self, Self::Google | Self::Github)
    }

    pub fn device_page(self) -> Option<&'static str> {
        match self {
            Self::Yandex => Some("https://oauth.yandex.ru/device"),
            Self::Github => Some("https://github.com/login/device"),
            _ => None,
        }
    }

    pub fn device_code_available(self, has_secret: bool) -> bool {
        self == Self::Github || (self == Self::Yandex && has_secret)
    }

    fn authorize_url(self) -> &'static str {
        match self {
            Self::Google => "https://accounts.google.com/o/oauth2/v2/auth",
            Self::Github => "https://github.com/login/oauth/authorize",
            Self::Yandex => "https://oauth.yandex.ru/authorize",
            Self::Vk => "https://id.vk.ru/authorize",
        }
    }

    fn token_url(self) -> &'static str {
        match self {
            Self::Google => "https://oauth2.googleapis.com/token",
            Self::Github => "https://github.com/login/oauth/access_token",
            Self::Yandex => "https://oauth.yandex.ru/token",
            Self::Vk => "https://id.vk.ru/oauth2/auth",
        }
    }

    fn scope(self) -> &'static str {
        match self {
            Self::Google => "openid profile https://www.googleapis.com/auth/youtube.readonly",
            Self::Github => "read:user",
            Self::Yandex => "login:info",
            Self::Vk => "vkid.personal_info",
        }
    }
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default)]
pub struct Registration {
    pub client_id: String,
    pub client_secret: String,
}

#[derive(Clone, Deserialize, Serialize)]
struct Linked {
    registration: Registration,
    display_name: String,
    access_token: String,
    refresh_token: Option<String>,
    expires_at: Option<u64>,
    device_id: Option<String>,
}

#[derive(Default, Deserialize, Serialize)]
#[serde(default)]
struct Vault {
    youtube_key: String,
    accounts: BTreeMap<Provider, Linked>,
    registrations: BTreeMap<Provider, Registration>,
    github_profile: Option<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    yandex_music: Vec<yandex_music::Session>,
}

#[derive(Clone)]
pub struct Accounts {
    file: PathBuf,
    gate: Arc<Mutex<()>>,
    http: reqwest::Client,
    refresh: Arc<tokio::sync::Mutex<()>>,
}

pub struct Pending {
    provider: Provider,
    registration: Registration,
    verifier: String,
    state: String,
    expires_at: u64,
}

pub struct DevicePrompt {
    pub provider: Provider,
    pub page: &'static str,
    pub code: String,
}

#[derive(Deserialize)]
struct DeviceCode {
    device_code: String,
    user_code: String,
    expires_in: u64,
    interval: Option<u64>,
}

enum Callback {
    Authorized {
        code: String,
        device_id: Option<String>,
    },
    Denied,
}

impl Accounts {
    pub fn new(config: &Path) -> Result<Self> {
        Ok(Self {
            file: config.join("accounts.json"),
            gate: Default::default(),
            http: reqwest::Client::builder()
                .connect_timeout(Duration::from_secs(5))
                .timeout(Duration::from_secs(15))
                .redirect(reqwest::redirect::Policy::none())
                .user_agent("Ornit-desktop/0.1")
                .build()?,
            refresh: Default::default(),
        })
    }

    fn vault(&self) -> Result<Vault> {
        match fs::symlink_metadata(&self.file) {
            Ok(metadata) => ensure!(
                metadata.is_file() && metadata.permissions().mode() & 0o077 == 0,
                "Файл привязок должен быть обычным локальным файлом с правами 600"
            ),
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Vault::default()),
            Err(_) => bail!("Не удалось открыть локальное хранилище аккаунтов"),
        }
        Ok(read_json(&self.file)?.unwrap_or_default())
    }

    fn update(&self, edit: impl FnOnce(&mut Vault) -> Result<()>) -> Result<()> {
        let _guard = self
            .gate
            .lock()
            .map_err(|_| anyhow::anyhow!("Хранилище аккаунтов недоступно"))?;
        let mut vault = self.vault()?;
        edit(&mut vault)?;
        write_json(&self.file, &vault)
    }

    pub fn labels(&self) -> Result<BTreeMap<Provider, String>> {
        Ok(self
            .vault()?
            .accounts
            .into_iter()
            .map(|(provider, linked)| (provider, linked.display_name))
            .collect())
    }

    pub fn registrations(&self) -> Result<BTreeMap<Provider, bool>> {
        let vault = self.vault()?;
        let mut configured: BTreeMap<_, _> = vault
            .accounts
            .iter()
            .map(|(&provider, linked)| (provider, !linked.registration.client_secret.is_empty()))
            .collect();
        configured.extend(
            vault
                .registrations
                .into_iter()
                .map(|(provider, registration)| (provider, !registration.client_secret.is_empty())),
        );
        if bundled_registration(Provider::Github).is_some() {
            configured.entry(Provider::Github).or_insert(false);
        }
        Ok(configured)
    }

    pub fn registration(&self, provider: Provider) -> Result<Registration> {
        let mut vault = self.vault()?;
        vault
            .registrations
            .remove(&provider)
            .or_else(|| {
                vault
                    .accounts
                    .remove(&provider)
                    .map(|linked| linked.registration)
            })
            .or_else(|| bundled_registration(provider))
            .with_context(|| format!("Сначала настройте приложение для {}", provider.name()))
    }

    pub fn save_registration(&self, provider: Provider, registration: Registration) -> Result<()> {
        let registration = validate_registration(registration)?;
        ensure!(
            provider != Provider::Google || !registration.client_secret.is_empty(),
            "Укажите Client Secret настольного клиента Google"
        );
        self.update(|vault| {
            vault.registrations.insert(provider, registration);
            Ok(())
        })
    }

    pub fn youtube_key_present(&self) -> Result<bool> {
        Ok(!self.vault()?.youtube_key.is_empty())
    }

    pub fn set_youtube_key(&self, key: &str) -> Result<()> {
        let key = key.trim();
        ensure!(
            key.len() <= 256
                && key
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"_-".contains(&c)),
            "Проверьте формат ключа YouTube Data API"
        );
        self.update(|vault| {
            vault.youtube_key = key.to_owned();
            Ok(())
        })
    }

    pub fn disconnect(&self, provider: Provider) -> Result<()> {
        self.update(|vault| {
            if let Some(linked) = vault.accounts.remove(&provider) {
                vault
                    .registrations
                    .entry(provider)
                    .or_insert(linked.registration);
            }
            Ok(())
        })
    }

    pub fn github_profile(&self) -> Result<Option<String>> {
        Ok(self.vault()?.github_profile)
    }

    pub async fn save_github_profile(&self, input: &str) -> Result<String> {
        let login = github_login(input)?;
        let profile: Value = self
            .request(github_api(&self.http, &format!("users/{login}")))
            .await
            .context("GitHub не подтвердил публичный профиль. Проверьте ник или ссылку")?;
        let login = github_login(profile["login"].as_str().context("GitHub не вернул ник")?)?;
        self.update(|vault| {
            vault.github_profile = Some(login.clone());
            Ok(())
        })?;
        Ok(login)
    }

    pub fn remove_github_profile(&self) -> Result<()> {
        self.update(|vault| {
            vault.github_profile = None;
            Ok(())
        })
    }

    pub async fn connect_device(
        &self,
        provider: Provider,
        registration: Registration,
        stop: CancellationToken,
        show: impl FnOnce(DevicePrompt),
    ) -> Result<()> {
        let registration = validate_registration(registration)?;
        let page = provider
            .device_page()
            .context("Этот сервис использует вход в браузере")?;
        ensure!(
            provider.device_code_available(!registration.client_secret.is_empty()),
            "Для входа по коду Яндекса настройте Client Secret"
        );
        let endpoint = if provider == Provider::Yandex {
            "https://oauth.yandex.ru/device/code"
        } else {
            "https://github.com/login/device/code"
        };
        tokio::select! {
            biased;
            _ = stop.cancelled() => bail!("Привязка отменена"),
            result = async {
                let code: DeviceCode = self.request(self.http.post(endpoint).form(&[
                    ("client_id", registration.client_id.as_str()), ("scope", provider.scope()),
                ])).await.context("Не удалось получить код. Проверьте регистрацию клиента и разрешение Device Flow")?;
                ensure!(valid_user_code(&code.user_code)
                    && !code.device_code.is_empty() && code.device_code.len() <= 4096
                    && code.expires_in > 0, "Сервис вернул неверный код");
                let lifetime = Duration::from_secs(code.expires_in.min(900));
                let delay = code.interval.unwrap_or(5).max(1);
                show(DevicePrompt { provider, page, code: code.user_code });
                let response = timeout(lifetime, self.poll_device(provider, &registration, &code.device_code, delay)).await
                    .context("Срок кода истёк. Запросите новый")??;
                self.save_link(provider, registration, None, response).await
            } => result,
        }
    }

    async fn poll_device(
        &self,
        provider: Provider,
        registration: &Registration,
        code: &str,
        mut delay: u64,
    ) -> Result<TokenResponse> {
        let mut form = vec![("client_id", registration.client_id.as_str())];
        if provider == Provider::Yandex {
            form.extend([
                ("grant_type", "device_code"),
                ("code", code),
                ("client_secret", registration.client_secret.as_str()),
            ]);
        } else {
            form.extend([
                ("grant_type", "urn:ietf:params:oauth:grant-type:device_code"),
                ("device_code", code),
            ]);
        }
        loop {
            sleep(Duration::from_secs(delay)).await;
            let response: TokenResponse = self
                .response_json(self.http.post(provider.token_url()).form(&form), true)
                .await?;
            match response.error.as_deref() {
                None if response
                    .access_token
                    .as_ref()
                    .is_some_and(|token| !token.is_empty()) =>
                {
                    return Ok(response);
                }
                Some("authorization_pending") => {}
                Some("slow_down") => {
                    delay = delay.saturating_add(5).max(response.interval.unwrap_or(0))
                }
                Some("access_denied") => bail!("Вход отменён на странице сервиса"),
                Some("expired_token" | "invalid_grant") => {
                    bail!("Срок кода истёк. Запросите новый")
                }
                _ => bail!("Сервис не подтвердил вход по коду. Проверьте регистрацию приложения"),
            }
        }
    }

    pub async fn connect(
        &self,
        provider: Provider,
        registration: Registration,
        stop: CancellationToken,
    ) -> Result<()> {
        ensure!(
            provider != Provider::Vk,
            "Для VK ID используйте ручное завершение входа"
        );
        let (pending, auth) = prepare(provider, registration)?;
        let listener = TcpListener::bind(("127.0.0.1", 8766))
            .await
            .context("Порт 8766 занят. Освободите его или отмените другой вход")?;
        open_consent(auth).await?;
        let callback = tokio::select! {
            biased;
            _ = stop.cancelled() => bail!("Привязка отменена"),
            result = timeout(SESSION_TIME, wait_callback(&listener, &pending)) =>
                result.context("Время ожидания входа истекло")??,
        };
        tokio::select! {
            biased;
            _ = stop.cancelled() => bail!("Привязка отменена"),
            result = self.complete(pending, callback) => result,
        }
    }

    pub async fn begin_vk(&self, registration: Registration) -> Result<Pending> {
        // The VK ID web application accepts a loopback callback on port 80, not 8766.
        // Do not send the temporary code to a local service that is already listening.
        for address in ["127.0.0.1:80", "[::1]:80"] {
            if timeout(Duration::from_millis(250), TcpStream::connect(address))
                .await
                .is_ok_and(|result| result.is_ok())
            {
                bail!("Порт localhost:80 занят. Не начинайте ручную привязку VK, пока порт занят");
            }
        }
        let (pending, url) = prepare(Provider::Vk, registration)?;
        open_consent(url).await?;
        Ok(pending)
    }

    pub async fn finish_vk(&self, pending: Pending, callback: &str) -> Result<()> {
        ensure!(
            pending.provider == Provider::Vk && pending.expires_at > unix_now(),
            "Время входа истекло. Начните вход в VK заново"
        );
        let url = Url::parse(callback.trim())
            .map_err(|_| anyhow::anyhow!("Вставьте адрес из адресной строки браузера"))?;
        let response = parse_callback(&url, &pending)?;
        self.complete(pending, response).await
    }

    async fn complete(&self, pending: Pending, callback: Callback) -> Result<()> {
        let Callback::Authorized { code, device_id } = callback else {
            bail!("Пользователь или сервис отменил вход");
        };
        let mut form = vec![
            ("grant_type", "authorization_code"),
            ("client_id", pending.registration.client_id.as_str()),
            ("code", code.as_str()),
            ("redirect_uri", pending.provider.redirect()),
            ("code_verifier", pending.verifier.as_str()),
        ];
        if !pending.registration.client_secret.is_empty() && pending.provider != Provider::Vk {
            form.push(("client_secret", &pending.registration.client_secret));
        }
        if pending.provider == Provider::Vk {
            form.push((
                "device_id",
                device_id
                    .as_deref()
                    .context("VK не вернул идентификатор устройства")?,
            ));
            form.push(("state", &pending.state));
        }
        let response: TokenResponse = self
            .request(self.http.post(pending.provider.token_url()).form(&form))
            .await
            .context("Провайдер не разрешил обмен кода. Проверьте Client ID, секрет и callback")?;
        if pending.provider == Provider::Vk && response.state.as_deref() != Some(&pending.state) {
            bail!("VK не подтвердил состояние запроса");
        }
        self.save_link(pending.provider, pending.registration, device_id, response)
            .await
    }

    async fn save_link(
        &self,
        provider: Provider,
        registration: Registration,
        device_id: Option<String>,
        response: TokenResponse,
    ) -> Result<()> {
        let access_token = response
            .access_token
            .filter(|value| !value.is_empty())
            .context("Провайдер не выдал токен")?;
        let display_name = self
            .profile(provider, &registration.client_id, &access_token)
            .await?;
        self.update(|vault| {
            vault
                .registrations
                .entry(provider)
                .or_insert_with(|| registration.clone());
            vault.accounts.insert(
                provider,
                Linked {
                    registration,
                    display_name,
                    access_token,
                    refresh_token: response.refresh_token,
                    expires_at: response
                        .expires_in
                        .map(|seconds| unix_now().saturating_add(seconds)),
                    device_id,
                },
            );
            Ok(())
        })
    }

    async fn profile(&self, provider: Provider, client_id: &str, token: &str) -> Result<String> {
        let request = match provider {
            Provider::Google => self
                .http
                .get("https://openidconnect.googleapis.com/v1/userinfo")
                .bearer_auth(token),
            Provider::Github => github_api(&self.http, "user").bearer_auth(token),
            Provider::Yandex => self
                .http
                .get("https://login.yandex.ru/info")
                .header("Authorization", format!("OAuth {token}")),
            Provider::Vk => self
                .http
                .post("https://id.vk.ru/oauth2/user_info")
                .form(&[("client_id", client_id), ("access_token", token)]),
        };
        let result: Value = self.request(request).await?;
        ensure!(
            result.get("error").is_none(),
            "Сервис не подтвердил привязку аккаунта"
        );
        let name = match provider {
            Provider::Google => result["name"]
                .as_str()
                .or_else(|| result["given_name"].as_str()),
            Provider::Github => result["login"].as_str(),
            Provider::Yandex => result["display_name"]
                .as_str()
                .or_else(|| result["login"].as_str()),
            Provider::Vk => result["user"]["first_name"].as_str(),
        };
        Ok(short(name.unwrap_or("Аккаунт подтверждён"), 100))
    }

    async fn token(&self, provider: Provider) -> Result<String> {
        let _guard = self.refresh.lock().await;
        let linked = self.vault()?.accounts.remove(&provider).with_context(|| {
            format!(
                "Подключите {} в Настройки → Подключения → Другие сервисы",
                provider.name()
            )
        })?;
        if linked
            .expires_at
            .is_none_or(|expires| expires > unix_now() + 30)
        {
            return Ok(linked.access_token);
        }
        let refresh_token = linked
            .refresh_token
            .as_deref()
            .context("Срок входа истёк. Подключите аккаунт заново")?;
        let mut form = vec![
            ("grant_type", "refresh_token"),
            ("refresh_token", refresh_token),
            ("client_id", linked.registration.client_id.as_str()),
        ];
        if !linked.registration.client_secret.is_empty() && provider != Provider::Vk {
            form.push(("client_secret", &linked.registration.client_secret));
        }
        let state = random();
        if provider == Provider::Vk {
            form.push((
                "device_id",
                linked
                    .device_id
                    .as_deref()
                    .context("Отсутствует идентификатор устройства VK")?,
            ));
            form.push(("state", &state));
        }
        let reply: TokenResponse = self
            .request(self.http.post(provider.token_url()).form(&form))
            .await
            .context("Не удалось продлить вход. Подключите аккаунт заново")?;
        if provider == Provider::Vk && reply.state.as_deref() != Some(&state) {
            bail!("VK не подтвердил состояние запроса");
        }
        let token = reply
            .access_token
            .filter(|value| !value.is_empty())
            .context("Срок входа истёк. Подключите аккаунт заново")?;
        self.update(|vault| {
            let current = vault
                .accounts
                .get_mut(&provider)
                .filter(|value| value.access_token == linked.access_token)
                .context("Привязка аккаунта уже изменилась")?;
            current.access_token = token.clone();
            if let Some(refresh) = reply.refresh_token {
                current.refresh_token = Some(refresh);
            }
            current.expires_at = reply
                .expires_in
                .map(|seconds| unix_now().saturating_add(seconds));
            Ok(())
        })?;
        Ok(token)
    }

    async fn request<T: serde::de::DeserializeOwned>(&self, request: RequestBuilder) -> Result<T> {
        self.response_json(request, false).await
    }

    async fn response_json<T: serde::de::DeserializeOwned>(
        &self,
        request: RequestBuilder,
        oauth_device_error: bool,
    ) -> Result<T> {
        let response = request
            .header("Accept", "application/json")
            .send()
            .await
            .map_err(|_| anyhow::anyhow!("Сервис не ответил"))?;
        ensure!(
            response.status().is_success()
                || (oauth_device_error && response.status() == reqwest::StatusCode::BAD_REQUEST),
            "Сервис ответил HTTP {}",
            response.status().as_u16()
        );
        let mut bytes = Vec::new();
        let mut stream = response.bytes_stream();
        while let Some(part) = stream
            .try_next()
            .await
            .map_err(|_| anyhow::anyhow!("Не удалось прочитать ответ сервиса"))?
        {
            ensure!(
                bytes.len().saturating_add(part.len()) <= RESPONSE_LIMIT,
                "Ответ сервиса слишком большой"
            );
            bytes.extend(part);
        }
        serde_json::from_slice(&bytes)
            .map_err(|_| anyhow::anyhow!("Сервис вернул некорректный ответ"))
    }

    pub async fn execute(&self, name: &str, args: &str, local: bool) -> Result<(String, Value)> {
        match name {
            "youtube_search" => self.youtube(args).await,
            "account_status" if local => {
                let args: AccountQuery = decode(args)?;
                if let Some(target) = args.provider {
                    let AccountTarget::Id(provider) = target else {
                        let profile = self.check_music_account(None).await?;
                        return Ok((
                            "Яндекс Музыка: аккаунт подтверждён".into(),
                            json!({"provider":"Яндекс Музыка","display_name":profile.name,"plus":profile.plus}),
                        ));
                    };
                    let vault = self.vault()?;
                    let linked = vault
                        .accounts
                        .get(&provider)
                        .with_context(|| format!("{} не подключён", provider.name()))?;
                    let token = self.token(provider).await?;
                    let name = self
                        .profile(provider, &linked.registration.client_id, &token)
                        .await?;
                    return Ok((
                        format!("{}: профиль подтверждён", provider.name()),
                        json!({"provider":provider.name(),"display_name":name}),
                    ));
                }
                let vault = self.vault()?;
                let mut providers: Vec<_> = vault.accounts.keys().map(|id| id.name()).collect();
                providers.extend(vault.yandex_music.iter().map(|_| "Яндекс Музыка"));
                Ok((
                    format!("Подключено аккаунтов: {}", providers.len()),
                    json!({"providers":providers}),
                ))
            }
            "github_read" if local => self.github(args).await,
            _ => bail!("Для работы с аккаунтами выберите локальную модель"),
        }
    }

    async fn youtube(&self, args: &str) -> Result<(String, Value)> {
        let args: VideoQuery = decode(args)?;
        let query = args.query.trim();
        ensure!(
            !query.is_empty() && query.chars().count() <= 180,
            "Введите поисковый запрос до 180 символов"
        );
        let limit = args.limit.unwrap_or(5).clamp(1, 10).to_string();
        let request = self
            .http
            .get("https://youtube.googleapis.com/youtube/v3/search")
            .query(&[
                ("part", "snippet"),
                ("type", "video"),
                ("q", query),
                ("maxResults", &limit),
            ]);
        let vault = self.vault()?;
        let request = if vault.youtube_key.is_empty() {
            ensure!(
                vault.accounts.contains_key(&Provider::Google),
                "Для поиска видео подключите Google в Настройки → Подключения → Другие сервисы"
            );
            request.bearer_auth(self.token(Provider::Google).await?)
        } else {
            request.query(&[("key", vault.youtube_key)])
        };
        let result: Value = self.request(request).await?;
        let videos = video_links(&result);
        Ok((
            format!("YouTube: найдено видео — {}", videos.len()),
            json!({"videos":videos,"links":videos}),
        ))
    }

    async fn github(&self, args: &str) -> Result<(String, Value)> {
        let args: GithubQuery = decode(args)?;
        let rows: Vec<Value> = match args.action {
            GithubAction::Repositories => {
                let vault = self.vault()?;
                let request = if let Some(owner) = args.owner {
                    self.github_public_repos(&owner)?
                } else if let Some(owner) = vault.github_profile {
                    self.github_public_repos(&owner)?
                } else if vault.accounts.contains_key(&Provider::Github) {
                    github_api(&self.http, "user/repos")
                        .bearer_auth(self.token(Provider::Github).await?)
                        .query(&[("visibility", "public"), ("affiliation", "owner")])
                } else {
                    bail!(
                        "Укажите ник или ссылку на профиль GitHub. Его можно запомнить в Настройки → Подключения → Другие сервисы → GitHub"
                    );
                };
                self.request(request.query(&[("sort", "updated"), ("per_page", "10")]))
                    .await?
            }
            GithubAction::Issues => {
                let repo = args
                    .repository
                    .context("Укажите ссылку на репозиторий или его имя в формате владелец/имя")?;
                let repo = github_repo(&repo)?;
                let entry: Value = self
                    .request(github_api(&self.http, &format!("repos/{repo}")))
                    .await?;
                ensure!(
                    entry["private"] == false,
                    "Доступны задачи публичных репозиториев"
                );
                self.request(
                    github_api(&self.http, &format!("repos/{repo}/issues"))
                        .query(&[("state", "open"), ("per_page", "15")]),
                )
                .await?
            }
        };
        let links: Vec<_> = rows
            .iter()
            .filter(|row| row.get("pull_request").is_none() && row["private"] != true)
            .filter_map(|row| {
                let name = row["title"]
                    .as_str()
                    .or_else(|| row["full_name"].as_str())?;
                let link = Url::parse(row["html_url"].as_str()?).ok()?;
                (link.scheme() == "https"
                    && link.host_str() == Some("github.com")
                    && link.username().is_empty()
                    && link.password().is_none()
                    && link.query().is_none())
                .then(|| json!({"title":short(name,140),"url":link.as_str()}))
            })
            .take(10)
            .collect();
        Ok((
            format!("GitHub: найдено записей — {}", links.len()),
            json!({"links":links}),
        ))
    }

    fn github_public_repos(&self, owner: &str) -> Result<RequestBuilder> {
        let owner = github_login(owner)?;
        Ok(github_api(&self.http, &format!("users/{owner}/repos")).query(&[("type", "owner")]))
    }
}

pub fn schemas() -> [Value; 3] {
    [
        schema(
            "youtube_search",
            "Найти публичные видео на YouTube через YouTube Data API. Возвращает названия и ссылки на видео, без скачивания.",
            json!({"query":{"type":"string"},"limit":{"type":"integer","minimum":1,"maximum":10}}),
            &["query"],
        ),
        schema(
            "account_status",
            "Проверить подключённые аккаунты. Для основного аккаунта Яндекс Музыки и статуса Плюса укажи yandex_music, для Яндекс ID — yandex.",
            json!({"provider":{"type":"string","enum":["google","github","yandex","yandex_music","vk"]}}),
            &[],
        ),
        schema(
            "github_read",
            "Посмотреть публичные репозитории или открытые задачи на GitHub. Для публичных данных вход не нужен. Для repositories укажи ник или ссылку на профиль; если пользователь просит о своих репозиториях, используй сохранённый профиль.",
            json!({"action":{"type":"string","enum":["repositories","issues"]},
                "owner":{"type":"string","description":"Ник или ссылка на публичный профиль для repositories"},
                "repository":{"type":"string","description":"Ссылка на GitHub-репозиторий или владелец/имя для issues"}}),
            &["action"],
        ),
    ]
}

fn validate_registration(mut registration: Registration) -> Result<Registration> {
    registration.client_id = registration.client_id.trim().to_owned();
    registration.client_secret = registration.client_secret.trim().to_owned();
    ensure!(
        (1..=512).contains(&registration.client_id.len())
            && registration
                .client_id
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c)),
        "Проверьте Client ID"
    );
    ensure!(
        registration.client_secret.len() <= 512
            && !registration.client_secret.chars().any(char::is_control),
        "Проверьте Client Secret"
    );
    Ok(registration)
}

fn bundled_registration(provider: Provider) -> Option<Registration> {
    if provider != Provider::Github {
        return None;
    }
    validate_registration(Registration {
        client_id: option_env!("ORNIT_GITHUB_CLIENT_ID")?.to_owned(),
        client_secret: String::new(),
    })
    .ok()
}

fn prepare(provider: Provider, registration: Registration) -> Result<(Pending, Url)> {
    let registration = validate_registration(registration)?;
    ensure!(
        !provider.needs_secret() || !registration.client_secret.is_empty(),
        "Укажите Client Secret из кабинета разработчика или выберите вход по коду"
    );
    let pending = Pending {
        provider,
        registration,
        verifier: random(),
        state: random(),
        expires_at: unix_now() + SESSION_TIME.as_secs(),
    };
    let challenge = URL_SAFE_NO_PAD.encode(ring::digest::digest(
        &ring::digest::SHA256,
        pending.verifier.as_bytes(),
    ));
    let mut url = Url::parse(provider.authorize_url())?;
    {
        let mut query = url.query_pairs_mut();
        query
            .append_pair("response_type", "code")
            .append_pair("client_id", &pending.registration.client_id)
            .append_pair("redirect_uri", provider.redirect())
            .append_pair("scope", provider.scope())
            .append_pair("state", &pending.state)
            .append_pair("code_challenge", &challenge)
            .append_pair("code_challenge_method", "S256");
        if provider == Provider::Google {
            query
                .append_pair("access_type", "offline")
                .append_pair("prompt", "consent");
        }
    }
    Ok((pending, url))
}

fn random() -> String {
    format!(
        "{}{}",
        uuid::Uuid::new_v4().simple(),
        uuid::Uuid::new_v4().simple()
    )
}

fn valid_user_code(code: &str) -> bool {
    (4..=24).contains(&code.len())
        && code
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-')
}

fn unix_now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

async fn open_consent(url: Url) -> Result<()> {
    tokio::task::spawn_blocking(move || {
        AppInfo::launch_default_for_uri(url.as_str(), None::<&AppLaunchContext>)
    })
    .await?
    .map_err(|_| anyhow::anyhow!("Не удалось открыть страницу входа в браузере"))
}

fn parse_callback(url: &Url, pending: &Pending) -> Result<Callback> {
    let expected = Url::parse(pending.provider.redirect())?;
    ensure!(
        url.scheme() == expected.scheme()
            && url.host_str() == expected.host_str()
            && url.port_or_known_default() == expected.port_or_known_default()
            && url.path() == expected.path()
            && url.fragment().is_none()
            && url.username().is_empty()
            && url.password().is_none(),
        "Это не адрес возврата выбранного сервиса"
    );
    let mut values = BTreeMap::new();
    for (key, value) in url
        .query_pairs()
        .filter(|(key, _)| matches!(key.as_ref(), "state" | "code" | "error" | "device_id"))
    {
        ensure!(
            value.len() <= 4096
                && values
                    .insert(key.into_owned(), value.into_owned())
                    .is_none(),
            "Провайдер вернул неверные параметры входа"
        );
    }
    ensure!(
        values.get("state") == Some(&pending.state),
        "Этот ответ не относится к текущему входу"
    );
    if values.contains_key("error") {
        return Ok(Callback::Denied);
    }
    let code = values
        .remove("code")
        .filter(|code| !code.is_empty())
        .context("Провайдер не вернул код входа")?;
    Ok(Callback::Authorized {
        code,
        device_id: values.remove("device_id").filter(|id| !id.is_empty()),
    })
}

async fn wait_callback(listener: &TcpListener, pending: &Pending) -> Result<Callback> {
    loop {
        let (mut stream, _) = listener.accept().await?;
        let result = timeout(Duration::from_secs(2), read_callback(&mut stream, pending)).await;
        if let Ok(Ok(callback)) = result {
            let _ = timeout(Duration::from_secs(1), reply(&mut stream, true)).await;
            return Ok(callback);
        }
        let _ = timeout(Duration::from_secs(1), reply(&mut stream, false)).await;
    }
}

async fn read_callback(stream: &mut TcpStream, pending: &Pending) -> Result<Callback> {
    let mut bytes = Vec::new();
    let mut buffer = [0u8; 2048];
    while !bytes.windows(4).any(|window| window == b"\r\n\r\n") {
        let n = stream.read(&mut buffer).await?;
        ensure!(
            n > 0 && bytes.len() + n <= 16_384,
            "Неверный ответ браузера"
        );
        bytes.extend_from_slice(&buffer[..n]);
    }
    let header = std::str::from_utf8(&bytes)?;
    ensure!(
        header
            .lines()
            .any(|line| line.eq_ignore_ascii_case("Host: 127.0.0.1:8766")),
        "Неверный адрес локального запроса"
    );
    let path = header
        .lines()
        .next()
        .and_then(|line| line.strip_prefix("GET "))
        .and_then(|line| line.split_once(' '))
        .map(|(path, _)| path)
        .filter(|path| path.starts_with("/oauth/callback?"))
        .context("Неверный callback")?;
    parse_callback(
        &Url::parse(&format!("http://127.0.0.1:8766{path}"))?,
        pending,
    )
}

async fn reply(stream: &mut TcpStream, accepted: bool) -> Result<()> {
    let (status, body) = if accepted {
        (
            "200 OK",
            "Ответ получен. Вернитесь в Орнит, чтобы увидеть результат.",
        )
    } else {
        (
            "400 Bad Request",
            "Этот ответ не принят. Проверьте окно Орнита.",
        )
    };
    let response = format!(
        "HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {}\r\n\
        Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    stream.write_all(response.as_bytes()).await?;
    Ok(())
}

fn short(s: &str, limit: usize) -> String {
    s.chars()
        .filter(|ch| !ch.is_control())
        .take(limit)
        .collect()
}

fn video_links(result: &Value) -> Vec<Value> {
    result["items"].as_array().into_iter().flatten().filter_map(|item| {
        let id = item["id"]["videoId"].as_str()?;
        if id.len() != 11 || !id.bytes().all(|c| c.is_ascii_alphanumeric() || b"_-".contains(&c)) {
            return None;
        }
        let title = short(item["snippet"]["title"].as_str()?, 150);
        let channel = short(item["snippet"]["channelTitle"].as_str().unwrap_or_default(), 100);
        Some(json!({"title":title,"channel":channel,"url":format!("https://www.youtube.com/watch?v={id}")}))
    }).take(10).collect()
}

fn github_api(http: &reqwest::Client, path: &str) -> RequestBuilder {
    http.get(format!("https://api.github.com/{path}"))
        .header("X-GitHub-Api-Version", "2022-11-28")
}

fn github_login(input: &str) -> Result<String> {
    let input = input.trim();
    let login = input
        .strip_prefix("https://github.com/")
        .map(|path| path.trim_end_matches('/'))
        .unwrap_or_else(|| input.trim_start_matches('@'));
    ensure!(
        (1..=39).contains(&login.len())
            && !login.starts_with('-')
            && !login.ends_with('-')
            && !login.contains("--")
            && login
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-'),
        "Укажите ник или ссылку на профиль GitHub"
    );
    Ok(login.to_owned())
}

fn github_repo(input: &str) -> Result<String> {
    let input = input.trim();
    let path = input
        .strip_prefix("https://github.com/")
        .unwrap_or(input)
        .trim_end_matches('/');
    ensure!(
        path.split_once('/').is_some_and(|(owner, name)| {
            github_login(owner).is_ok()
                && !owner.starts_with('@')
                && name != "."
                && name != ".."
                && !name.is_empty()
                && name.len() <= 100
                && name
                    .bytes()
                    .all(|byte| byte.is_ascii_alphanumeric() || b"._-".contains(&byte))
        }),
        "Укажите ссылку на репозиторий GitHub или его имя в формате владелец/имя"
    );
    Ok(path.to_owned())
}

#[derive(Deserialize)]
struct TokenResponse {
    access_token: Option<String>,
    refresh_token: Option<String>,
    expires_in: Option<u64>,
    state: Option<String>,
    error: Option<String>,
    interval: Option<u64>,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum AccountTarget {
    YandexMusic,
    #[serde(untagged)]
    Id(Provider),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AccountQuery {
    provider: Option<AccountTarget>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct VideoQuery {
    query: String,
    limit: Option<u8>,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum GithubAction {
    Repositories,
    Issues,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct GithubQuery {
    action: GithubAction,
    repository: Option<String>,
    owner: Option<String>,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn vk_callback_checks_state_host_and_duplicate_parameters() {
        let (pending, url) = prepare(
            Provider::Vk,
            Registration {
                client_id: "123".into(),
                client_secret: String::new(),
            },
        )
        .unwrap();
        assert_eq!(url.host_str(), Some("id.vk.ru"));
        assert!(
            url.query_pairs()
                .any(|(key, value)| key == "code_challenge_method" && value == "S256")
        );
        let url = Url::parse(&format!(
            "http://localhost/?code=demo&state={}&device_id=test",
            pending.state
        ))
        .unwrap();
        let Callback::Authorized { device_id, .. } = parse_callback(&url, &pending).unwrap() else {
            panic!("expected authorization code");
        };
        assert_eq!(device_id.as_deref(), Some("test"));
        let mut tampered = url.clone();
        tampered.query_pairs_mut().append_pair("state", "wrong");
        assert!(parse_callback(&tampered, &pending).is_err());
        let mut foreign = url;
        foreign.set_host(Some("example.test")).unwrap();
        assert!(parse_callback(&foreign, &pending).is_err());
        let denied = Url::parse(&format!(
            "http://localhost/?error=access_denied&state={}",
            pending.state
        ))
        .unwrap();
        assert!(matches!(
            parse_callback(&denied, &pending).unwrap(),
            Callback::Denied
        ));
    }

    #[test]
    fn saves_credentials_with_private_permissions() {
        let dir = tempfile::tempdir().unwrap();
        let accounts = Accounts::new(dir.path()).unwrap();
        accounts.set_youtube_key("fixture_key").unwrap();
        assert!(accounts.youtube_key_present().unwrap());
        assert_eq!(
            accounts.file.metadata().unwrap().permissions().mode() & 0o777,
            0o600
        );
        fs::set_permissions(&accounts.file, fs::Permissions::from_mode(0o644)).unwrap();
        assert!(accounts.youtube_key_present().is_err());
    }

    #[test]
    fn registration_remains_after_unlinking_a_legacy_account() {
        let dir = tempfile::tempdir().unwrap();
        let accounts = Accounts::new(dir.path()).unwrap();
        accounts
            .update(|vault| {
                vault.accounts.insert(
                    Provider::Yandex,
                    Linked {
                        registration: Registration {
                            client_id: "sample_id".into(),
                            client_secret: "sample_secret".into(),
                        },
                        display_name: "Тест".into(),
                        access_token: "sample_token".into(),
                        refresh_token: None,
                        expires_at: None,
                        device_id: None,
                    },
                );
                Ok(())
            })
            .unwrap();
        assert_eq!(
            accounts.registrations().unwrap().get(&Provider::Yandex),
            Some(&true)
        );
        accounts.disconnect(Provider::Yandex).unwrap();
        assert!(accounts.labels().unwrap().is_empty());
        assert_eq!(
            accounts.registration(Provider::Yandex).unwrap().client_id,
            "sample_id"
        );
        assert!(
            !accounts
                .vault()
                .unwrap()
                .accounts
                .contains_key(&Provider::Yandex)
        );
        assert!(Provider::Github.device_code_available(false));
        assert!(!Provider::Yandex.device_code_available(false));
        assert!(valid_user_code("ABCD-EF01"));
        assert!(!valid_user_code("code\nanother"));
    }

    #[test]
    fn accepts_github_nicknames_and_public_urls() {
        assert_eq!(github_login("@newfpv").unwrap(), "newfpv");
        assert_eq!(
            github_login(" https://github.com/newfpv/ ").unwrap(),
            "newfpv"
        );
        assert_eq!(
            github_repo("https://github.com/newfpv/YaJarvis").unwrap(),
            "newfpv/YaJarvis"
        );
        assert!(github_login("https://github.com.attacker.invalid/newfpv").is_err());
        assert!(github_login("https://github.com/newfpv/YaJarvis").is_err());
        assert!(github_repo("newfpv/../user").is_err());
        assert!(github_repo("https://github.com/newfpv/YaJarvis?key=value").is_err());
    }

    #[tokio::test]
    #[ignore = "requires access to the public GitHub REST API"]
    async fn reads_public_github_without_oauth() {
        let dir = tempfile::tempdir().unwrap();
        let accounts = Accounts::new(dir.path()).unwrap();
        let login = accounts
            .save_github_profile("https://github.com/newfpv")
            .await
            .unwrap();
        assert_eq!(login.to_lowercase(), "newfpv");
        let (_, repos) = accounts
            .execute("github_read", r#"{"action":"repositories"}"#, true)
            .await
            .unwrap();
        assert!(!repos["links"].as_array().unwrap().is_empty());
        let (_, issues) = accounts
            .execute(
                "github_read",
                r#"{"action":"issues","repository":"https://github.com/newfpv/YaJarvis"}"#,
                true,
            )
            .await
            .unwrap();
        assert!(issues["links"].is_array());
        assert!(accounts.labels().unwrap().is_empty());
    }

    #[test]
    fn formats_only_public_links_from_valid_video_ids() {
        let data = json!({"items":[
            {"id":{"videoId":"abcDEF_1234"},"snippet":{"title":"test","channelTitle":"test"}},
            {"id":{"videoId":"?redirect=/"},"snippet":{"title":"bad"}}
        ]});
        let links = video_links(&data);
        assert_eq!(links.len(), 1);
        assert_eq!(
            links[0]["url"],
            "https://www.youtube.com/watch?v=abcDEF_1234"
        );
    }
}
