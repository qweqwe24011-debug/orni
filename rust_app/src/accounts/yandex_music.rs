use std::time::{Duration, Instant};

use anyhow::{Context, Result, anyhow, bail, ensure};
use serde::{Deserialize, Serialize};
use tokio::time::{sleep, timeout};
use tokio_util::sync::CancellationToken;
use yamuse::{
    Client, ClientBuilder, DeviceAuthOptions, Error,
    models::{DeviceCode, OAuthToken, Status},
};

use super::{Accounts, short, unix_now, valid_user_code};

// Only the short, human-readable code crosses the boundary into the UI.
pub struct MusicCode {
    pub code: String,
    pub expires: Instant,
}

impl MusicCode {
    pub const PAGE: &'static str = "https://oauth.yandex.ru/device";
}

#[derive(Clone, Deserialize, Serialize)]
pub struct MusicProfile {
    pub uid: i64,
    pub name: String,
    pub login: String,
    pub plus: Option<bool>,
}

#[derive(Deserialize, Serialize)]
pub(super) struct Session {
    profile: MusicProfile,
    access_token: String,
    refresh_token: Option<String>,
    expires_at: Option<u64>,
}

fn options() -> DeviceAuthOptions {
    DeviceAuthOptions {
        device_name: "Ornit".into(),
        ..Default::default()
    }
}

// Do not propagate response bodies or the library's diagnostics to the UI or chat.
fn service_error(error: Error) -> anyhow::Error {
    match error {
        Error::Network(_) | Error::TimedOut => {
            anyhow!("Яндекс не ответил. Проверьте подключение к интернету")
        }
        Error::RateLimited { .. } => anyhow!("Слишком много запросов к Яндексу. Попробуйте позже"),
        Error::DeviceAuth(message) if message.contains("access_denied") => {
            anyhow!("Вход отменён на странице Яндекса")
        }
        Error::Unauthorized(_) | Error::DeviceAuth(_) => {
            anyhow!("Яндекс не подтвердил доступ. Войдите заново")
        }
        _ => anyhow!("Яндекс Музыка не подтвердила аккаунт. Попробуйте ещё раз"),
    }
}

fn profile(status: Status, owner: &str) -> Result<MusicProfile> {
    let account = status.account.context("Яндекс Музыка не вернула профиль")?;
    let uid = account
        .uid
        .filter(|id| *id > 0)
        .context("Войдите в свой аккаунт Яндекс Музыки")?;
    let login = short(account.login.as_deref().unwrap_or_default().trim(), 100);
    let name = [
        owner,
        account.display_name.as_deref().unwrap_or_default(),
        &login,
    ]
    .into_iter()
    .map(str::trim)
    .find(|name| !name.is_empty())
    .unwrap_or("Аккаунт Яндекс Музыки");
    Ok(MusicProfile {
        uid,
        name: short(name, 60),
        login,
        plus: status.plus.and_then(|value| value.has_plus),
    })
}

fn access_token(token: &mut OAuthToken) -> Result<String> {
    token
        .access_token
        .take()
        .filter(|value| {
            !value.is_empty() && value.len() <= 4096 && value.bytes().all(|b| b.is_ascii_graphic())
        })
        .context("Яндекс не подтвердил вход")
}

fn expires_at(token: &OAuthToken) -> Option<u64> {
    token
        .expires_in
        .map(|seconds| unix_now().saturating_add(seconds))
}

async fn authorize(client: &Client, show: impl FnOnce(MusicCode)) -> Result<OAuthToken> {
    let options = options();
    let DeviceCode {
        device_code,
        user_code,
        expires_in,
        interval,
        ..
    } = client
        .request_device_code(&options)
        .await
        .map_err(service_error)?;
    let device = device_code
        .filter(|s| !s.is_empty() && s.len() <= 4096)
        .context("Яндекс не выдал код устройства")?;
    let code = user_code
        .filter(|s| valid_user_code(s))
        .context("Яндекс не выдал код входа")?;
    let lifetime = Duration::from_secs(expires_in.unwrap_or(300).min(900));
    ensure!(!lifetime.is_zero(), "Код истёк. Запросите новый");
    let mut delay = Duration::from_secs(interval.unwrap_or(5).max(3));
    let expires = Instant::now() + lifetime;
    show(MusicCode { code, expires });
    timeout(lifetime, async {
        loop {
            sleep(delay.min(lifetime)).await;
            ensure!(Instant::now() < expires, "Код истёк. Запросите новый");
            match client.poll_device_token(&device, &options).await {
                Ok(Some(token)) => return Ok(token),
                Ok(None) => {}
                Err(Error::DeviceAuth(error)) if error.contains("slow_down") => {
                    delay = delay.saturating_add(Duration::from_secs(5));
                }
                Err(Error::RateLimited { retry_after, .. }) => {
                    delay = delay
                        .saturating_add(Duration::from_secs(5))
                        .max(retry_after.unwrap_or_default());
                }
                Err(error) => return Err(service_error(error)),
            }
        }
    })
    .await
    .context("Код истёк. Запросите новый")?
}

async fn fetch_profile(builder: ClientBuilder, access: &str, owner: &str) -> Result<MusicProfile> {
    let client = builder.token(access).build().map_err(service_error)?;
    let status = client.account_status().await.map_err(service_error)?;
    profile(status, owner)
}

impl Accounts {
    fn music_client(&self) -> ClientBuilder {
        Client::builder()
            .http_client(self.http.clone())
            .user_agent("Ornit-desktop/0.1")
    }

    pub fn music_profiles(&self) -> Result<Vec<MusicProfile>> {
        Ok(self
            .vault()?
            .yandex_music
            .into_iter()
            .map(|item| item.profile)
            .collect())
    }

    pub async fn connect_music(
        &self,
        owner: &str,
        stop: CancellationToken,
        show: impl FnOnce(MusicCode),
    ) -> Result<()> {
        ensure!(
            owner.chars().count() <= 60 && !owner.contains("://"),
            "Укажите короткое имя или оставьте поле пустым"
        );
        let session = tokio::select! {
            biased;
            _ = stop.cancelled() => bail!("Вход отменён"),
            result = async {
                let client = self.music_client().build().map_err(service_error)?;
                let mut token = authorize(&client, show).await?;
                let access_token = access_token(&mut token)?;
                Ok::<_, anyhow::Error>(Session {
                    profile: fetch_profile(self.music_client(), &access_token, owner).await?,
                    access_token,
                    expires_at: expires_at(&token),
                    refresh_token: token.refresh_token,
                })
            } => result?,
        };
        ensure!(!stop.is_cancelled(), "Вход отменён");
        self.save_music_session(session)
    }

    // The first entry is the primary account. Signing in again replaces just that user's session.
    fn save_music_session(&self, session: Session) -> Result<()> {
        self.update(|vault| {
            let sessions = &mut vault.yandex_music;
            if let Some(previous) = sessions
                .iter_mut()
                .find(|item| item.profile.uid == session.profile.uid)
            {
                *previous = session;
            } else {
                sessions.push(session);
            }
            Ok(())
        })
    }

    pub fn select_music_account(&self, uid: i64) -> Result<()> {
        self.update(|vault| {
            let sessions = &mut vault.yandex_music;
            let index = sessions
                .iter()
                .position(|item| item.profile.uid == uid)
                .context("Аккаунт уже отключён")?;
            sessions[..=index].rotate_right(1);
            Ok(())
        })
    }

    pub fn disconnect_music(&self, uid: i64) -> Result<()> {
        self.update(|vault| {
            vault.yandex_music.retain(|item| item.profile.uid != uid);
            Ok(())
        })
    }

    pub async fn check_music_account(&self, uid: Option<i64>) -> Result<MusicProfile> {
        let _guard = self.refresh.lock().await;
        let session = self
            .vault()?
            .yandex_music
            .into_iter()
            .find(|item| uid.is_none_or(|id| item.profile.uid == id))
            .context("Подключите Яндекс Музыку в Настройки → Подключения")?;
        let uid = session.profile.uid;
        let mut access = session.access_token;
        if session
            .expires_at
            .is_some_and(|expires| expires <= unix_now() + 30)
        {
            let refresh = session
                .refresh_token
                .context("Срок входа истёк. Войдите в Яндекс Музыку заново")?;
            let mut reply = self
                .music_client()
                .build()
                .map_err(service_error)?
                .refresh_token(&refresh, &options())
                .await
                .map_err(service_error)?;
            let renewed = access_token(&mut reply)?;
            self.update(|vault| {
                let current = vault.music_session_mut(uid, &access)?;
                current.access_token = renewed.clone();
                current.expires_at = expires_at(&reply);
                if let Some(refresh) = reply.refresh_token {
                    current.refresh_token = Some(refresh);
                }
                Ok(())
            })?;
            access = renewed;
        }
        let verified = fetch_profile(self.music_client(), &access, &session.profile.name).await?;
        ensure!(
            verified.uid == uid,
            "Яндекс вернул другой аккаунт. Войдите заново"
        );
        self.update(|vault| {
            vault.music_session_mut(uid, &access)?.profile = verified.clone();
            Ok(())
        })?;
        Ok(verified)
    }
}

impl super::Vault {
    fn music_session_mut(&mut self, uid: i64, token: &str) -> Result<&mut Session> {
        self.yandex_music
            .iter_mut()
            .find(|item| item.profile.uid == uid && item.access_token == token)
            .context("Привязка Яндекс Музыки уже изменилась")
    }
}

#[cfg(test)]
mod tests {
    use std::os::unix::fs::PermissionsExt;

    use serde_json::json;
    use tokio::{
        io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
        net::TcpListener,
    };

    use super::*;

    fn session(uid: i64, owner: &str) -> Session {
        let status = serde_json::from_value(json!({
            "account":{"uid":uid,"login":"demo","displayName":"Пример"},
            "plus":{"hasPlus":true},
            "defaultEmail":"private@example.test"
        }))
        .unwrap();
        Session {
            profile: profile(status, owner).unwrap(),
            access_token: "sample_access".into(),
            refresh_token: Some("sample_refresh".into()),
            expires_at: None,
        }
    }

    #[tokio::test]
    async fn checks_the_music_profile_with_only_the_user_token_and_keeps_minimal_data() {
        let listener = TcpListener::bind(("127.0.0.1", 0)).await.unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let server = tokio::spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut headers = BufReader::new(&mut stream).lines();
            assert!(
                headers
                    .next_line()
                    .await
                    .unwrap()
                    .unwrap()
                    .starts_with("GET /account/status ")
            );
            let mut authorized = false;
            while let Some(line) = headers.next_line().await.unwrap() {
                if line.is_empty() {
                    break;
                }
                authorized |= line.eq_ignore_ascii_case("Authorization: OAuth sample_access");
            }
            assert!(authorized);
            let body = r#"{"result":{"account":{"uid":123,"displayName":"Дима","login":"demo"},"plus":{"hasPlus":false},"defaultEmail":"unused@example.test"}}"#;
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            stream.write_all(response.as_bytes()).await.unwrap();
        });
        let builder = Client::builder()
            .base_url(url)
            .http_client(reqwest::Client::builder().no_proxy().build().unwrap());
        let verified = fetch_profile(builder, "sample_access", "").await.unwrap();
        server.await.unwrap();
        assert_eq!(
            serde_json::to_value(verified).unwrap(),
            json!({
                "uid":123,"name":"Дима","login":"demo","plus":false
            })
        );
    }

    #[tokio::test]
    async fn accounts_are_private_and_reconnecting_does_not_duplicate_them() {
        let dir = tempfile::tempdir().unwrap();
        let accounts = Accounts::new(dir.path()).unwrap();
        accounts.save_music_session(session(1, "")).unwrap();
        accounts.save_music_session(session(2, "Аня")).unwrap();
        accounts.select_music_account(2).unwrap();
        accounts.save_music_session(session(2, "Анна")).unwrap();
        let accounts = Accounts::new(dir.path()).unwrap();
        let profiles = accounts.music_profiles().unwrap();
        assert_eq!(profiles.len(), 2);
        assert_eq!(profiles[0].name, "Анна");
        assert_eq!(profiles[0].plus, Some(true));
        assert_eq!(profiles[1].name, "Пример");
        assert_eq!(
            accounts.file.metadata().unwrap().permissions().mode() & 0o777,
            0o600
        );
        let (_, result) = accounts
            .execute("account_status", "{}", true)
            .await
            .unwrap();
        assert_eq!(
            result,
            json!({"providers":["Яндекс Музыка","Яндекс Музыка"]})
        );
        assert!(
            accounts
                .execute("account_status", r#"{"provider":"yandex_music"}"#, false)
                .await
                .is_err()
        );
        accounts.disconnect_music(2).unwrap();
        assert_eq!(accounts.music_profiles().unwrap()[0].uid, 1);
        accounts.disconnect_music(1).unwrap();
        let file = std::fs::read_to_string(&accounts.file).unwrap();
        assert!(!file.contains("sample_"));
        assert!(accounts.music_profiles().unwrap().is_empty());
        let error = accounts
            .execute("account_status", r#"{"provider":"yandex_music"}"#, true)
            .await
            .unwrap_err();
        assert!(error.to_string().contains("Подключите Яндекс Музыку"));
        let error = accounts
            .execute("account_status", r#"{"provider":"yandex"}"#, true)
            .await
            .unwrap_err();
        assert!(error.to_string().contains("Яндекс ID"));
    }

    #[tokio::test]
    async fn cancelled_and_anonymous_logins_do_not_create_sessions() {
        let dir = tempfile::tempdir().unwrap();
        let accounts = Accounts::new(dir.path()).unwrap();
        let stop = CancellationToken::new();
        stop.cancel();
        assert!(
            accounts
                .connect_music("", stop, |_| panic!("cancelled"))
                .await
                .is_err()
        );
        assert!(profile(Status::default(), "Имя").is_err());
        let guest = serde_json::from_value(json!({"account":{"uid":0}})).unwrap();
        assert!(profile(guest, "Имя").is_err());
        assert!(!accounts.file.exists());
        assert!(
            !service_error(Error::DeviceAuth("private-data".into()))
                .to_string()
                .contains("private-data")
        );
    }

    #[tokio::test]
    #[ignore = "requests a temporary, unconfirmed code from Yandex; never displays or persists it"]
    async fn yandex_music_offers_device_login_on_a_clean_install() {
        let dir = tempfile::tempdir().unwrap();
        let accounts = Accounts::new(dir.path()).unwrap();
        let client = accounts
            .music_client()
            .build()
            .map_err(service_error)
            .unwrap();
        let options = options();
        let reply = client
            .request_device_code(&options)
            .await
            .map_err(service_error)
            .unwrap();
        assert!(reply.user_code.as_deref().is_some_and(valid_user_code));
        assert!(reply.expires_in.is_some_and(|n| n > 0));
        let device = reply.device_code.unwrap();
        sleep(Duration::from_secs(
            reply.interval.unwrap_or(5).clamp(3, 15),
        ))
        .await;
        let pending = client
            .poll_device_token(&device, &options)
            .await
            .map_err(service_error)
            .unwrap();
        assert!(pending.is_none());
        assert!(!accounts.file.exists());
    }
}
