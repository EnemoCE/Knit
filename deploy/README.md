# Knit для преподавателя

Это инструкция для новой установки на Linux с Python 3.12, venv, Git, systemd и
[Caddy 2](https://caddyserver.com/docs/install#debian-ubuntu-raspbian).
Понадобятся публичный IPv4 или домен, обычный пользователь с sudo и свободный порт 8000
на loopback. У преподавателя будет собственный аккаунт. SSH для просмотра сайта не нужен.

## 1. Подготовить сайт

Выполните на сервере в новой папке проекта. Введите реальный адрес сервера и почту
администратора. Программа отдельно спросит ключ без отображения в терминале,
создаст случайный секрет, закрытый файл окружения, unit systemd и фрагмент Caddyfile.
Она не меняет службы и сетевые правила.

```bash
git clone --branch feature/hybrid-rag-proposal https://github.com/EnemoCE/Knit.git Knit-site
cd Knit-site
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-report.txt
read -r -p 'Публичный IPv4 или домен сервера: ' HOST
read -r -p 'Почта администратора: ' ADMIN
.venv/bin/python deploy/prepare.py "$HOST" "$ADMIN"
.venv/bin/python -m knit.report.accounts
```

Если передан IPv4, в Caddyfile будет имя вида `203-0-113-10.sslip.io` с адресом сервера.
Для собственного домена заранее направьте его A-запись на сервер.
Пароль администратора задаётся последней командой. Ключ и пароль остаются на сервере.

## 2. Запустить Knit и проверить вход до публикации

Убедитесь, что имя службы `knit.service` свободно.

```bash
sudo install -m 644 runs/knit.service /etc/systemd/system/knit.service
sudo systemctl daemon-reload
sudo systemctl enable --now knit.service
curl --retry 10 --retry-connrefused --retry-delay 2 -fsS -o /dev/null http://127.0.0.1:8000/login
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/knit/status
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/register
```

Ожидаются успешная загрузка страницы входа, **401** для состояния без входа и **404**
для регистрации. При другом результате остановитесь до публикации. Журнал доступен
через `sudo journalctl -u knit.service -n 40`.

## 3. Принять HTTPS

Оставьте SSH для администрирования. Разрешите входящий TCP 443 в сетевых правилах
хостинга и на сервере. Порт 8000 остаётся локальным. У Caddy должен быть доступ к 443
для [проверки домена через TLS-ALPN](https://caddyserver.com/docs/automatic-https#tls-alpn-challenge).
Если на сервере уже есть сайты, проверьте, что имя из `runs/Caddyfile` свободно.
Добавьте блок один раз к действующей конфигурации.

```bash
cat runs/Caddyfile
sudo install -m 644 runs/Caddyfile /etc/caddy/knit.caddy
sudo grep -Fxq 'import /etc/caddy/knit.caddy' /etc/caddy/Caddyfile || printf '\nimport /etc/caddy/knit.caddy\n' | sudo tee -a /etc/caddy/Caddyfile
sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy
SITE=$(sed -n 's/^KNIT_PUBLIC_ORIGIN=//p' .env)
curl --retry 6 --retry-delay 5 --retry-all-errors -fsS -o /dev/null -w '%{http_code}\n' "$SITE/login"
printf '%s\n' "$SITE/admin"
```

Проверьте с другого устройства, что страница входа открывается по HTTPS и браузер
принимает сертификат. На `/admin` пригласите преподавателя по почте. До первого
сообщения можно [перенести подготовленный диалог](../knit/report/accounts/README.md#сервер-по-ссылке).
Предел на аккаунт по умолчанию 300 ₽. Передайте преподавателю только его одноразовую
ссылку из панели, лично. Она действует один час. Для выгрузки PDF нужен установленный
на сервере Chromium, доступный пользователю службы.
