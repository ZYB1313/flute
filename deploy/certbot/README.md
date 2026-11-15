# HTTPS 证书（Let's Encrypt）配置说明

> 本地开发**不需要**看这份文档。`docker-compose.core.yml` 起的后端栈直接走
> `http://localhost:8000`，无需域名和证书。
> 只有当你要把站点放到公网服务器上、用真实域名对外提供服务时，才需要按下面步骤做。

---

## 一、前置条件

| 条件 | 说明 |
|---|---|
| 一台公网服务器 | 有公网 IP，80 和 443 端口已在防火墙/安全组放开 |
| 一个域名 | 已解析 A 记录指向服务器公网 IP，`dig yourdomain.com` 能返回你的 IP |
| Docker Compose | 服务器上已装 |
| `.env` 配置 | `NGINX_SERVER_NAME=yourdomain.com`、`LETSENCRYPT_EMAIL=you@example.com` |

Let's Encrypt 的 HTTP-01 验证要求：**从公网访问 `http://yourdomain.com/.well-known/acme-challenge/xxx` 能拿到 certbot 写入的文件**。域名没解析对、80 端口没放开，验证一定失败。

---

## 二、申请证书（首次）

### 步骤 1：确认 ACME 路径可达

```bash
cd /path/to/kb-site
docker compose -f deploy/docker-compose.yml up -d nginx
# 应该返回 ok
curl http://yourdomain.com/nginx-health
```

如果这一步就失败，先解决域名解析和端口开放，不要往下走。

### 步骤 2：用 certbot 容器申请证书

```bash
# 创建 certbot 需要的目录
mkdir -p deploy/certbot/conf deploy/certbot/www

# 申请证书（standalone 模式会临时占用 80 端口，所以先停 nginx）
docker compose -f deploy/docker-compose.yml stop nginx

docker run --rm \
  -v "$(pwd)/deploy/certbot/conf:/etc/letsencrypt" \
  -v "$(pwd)/deploy/certbot/www:/var/www/certbot" \
  -p 80:80 \
  certbot/certbot certonly \
    --webroot -w /var/www/certbot \
    --email you@example.com \
    -d yourdomain.com \
    --agree-tos --no-eff-email
```

> 若 `--webroot` 模式因为 nginx 已停而拿不到文件，改用 `--standalone`：
> ```bash
> docker run --rm \
>   -v "$(pwd)/deploy/certbot/conf:/etc/letsencrypt" \
>   -p 80:80 \
>   certbot/certbot certonly --standalone \
>     --email you@example.com -d yourdomain.com \
>     --agree-tos --no-eff-email
> ```

成功后证书在 `deploy/certbot/conf/live/yourdomain.com/` 下，包含
`fullchain.pem`、`privkey.pem`、`chain.pem`。

### 步骤 3：打开 nginx 的 TLS 开关

编辑 `deploy/nginx/conf.d/app.conf`，文件里有两个标记：

1. **[TLS SWITCH 1]**（HTTP 块内）：取消注释 `return 301 https://$host$request_uri;`，并把该 server 块里从 `location /api/` 到结尾的所有 location 注释掉。这样 80 端口只做跳转和证书续期验证。
2. **[TLS SWITCH 2]**（文件末尾）：取消注释整个 `server { listen 443 ssl; ... }` 块。

### 步骤 4：挂载证书卷

编辑 `deploy/docker-compose.yml`，找到 `nginx` 服务下的这两行注释并取消注释：

```yaml
    volumes:
      - ./certbot/conf:/etc/letsencrypt:ro
      - ./certbot/www:/var/www/certbot:ro
```

### 步骤 5：抽出共享配置（避免两份 location 配置漂移）

`app.conf` 的 TLS 块里 `include /etc/nginx/snippets/kb-site.conf;`。你需要新建这个文件，把 HTTP 块里那些 `location` 指令（`/api/`、`/`、静态资源等，**不含** ACME 和 nginx-health）原样搬进去：

```bash
mkdir -p deploy/nginx/snippets
# 手工把 location 段落复制到 deploy/nginx/snippets/kb-site.conf
```

并在 `docker-compose.yml` 的 nginx `volumes` 里加一行：

```yaml
      - ./nginx/snippets:/etc/nginx/snippets:ro
```

### 步骤 6：校验并重启

```bash
docker compose -f deploy/docker-compose.yml up -d
docker compose -f deploy/docker-compose.yml exec nginx nginx -t   # 必须显示 syntax is ok / test is successful
docker compose -f deploy/docker-compose.yml restart nginx
curl -I https://yourdomain.com/health
```

---

## 三、自动续期

Let's Encrypt 证书有效期 90 天，必须自动续。

### 方式 A：宿主机 cron（推荐，简单）

```bash
crontab -e
```

加入：

```cron
# 每天 03:17 尝试续期（certbot 只在剩余 <30 天时才真正续）
17 3 * * * cd /path/to/kb-site && docker run --rm -v "$(pwd)/deploy/certbot/conf:/etc/letsencrypt" -v "$(pwd)/deploy/certbot/www:/var/www/certbot" certbot/certbot renew --webroot -w /var/www/certbot --quiet && docker compose -f deploy/docker-compose.yml exec -T nginx nginx -s reload >> /var/log/certbot-renew.log 2>&1
```

> 用 `--webroot` 续期时**不需要停 nginx**，因为 80 端口的 ACME location 仍然可达。这是上面步骤 3 要保留该 location 的原因。

### 方式 B：加一个 certbot 容器（不依赖宿主机 cron）

在 `deploy/docker-compose.yml` 里追加：

```yaml
  certbot:
    image: certbot/certbot
    container_name: kbsite-certbot
    restart: unless-stopped
    volumes:
      - ./certbot/conf:/etc/letsencrypt
      - ./certbot/www:/var/www/certbot
    entrypoint: >
      /bin/sh -c 'trap exit TERM;
      while :; do
        certbot renew --webroot -w /var/www/certbot --quiet;
        sleep 12h & wait $${!};
      done'
    networks:
      - kbsite-net
```

---

## 四、验证 HSTS 是否生效

```bash
curl -sI https://yourdomain.com/ | grep -i strict-transport-security
```

初始配置里 `max-age=300`（5 分钟）是**故意的**：HSTS 一旦下发，浏览器会在 `max-age` 内强制走 HTTPS，证书出问题时用户直接无法访问、清缓存才能恢复。

确认稳定运行一周后，再把它改大：

```nginx
add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
```

`preload` 选项**不要加**，除非你确定该域名及其所有子域永久只用 HTTPS——提交到 HSTS preload list 后回退极其困难。

---

## 五、常见失败原因

| 现象 | 原因 | 解决 |
|---|---|---|
| `Challenge failed ... Timeout during connect` | 80 端口未对公网开放 | 检查云服务器安全组、防火墙、`ufw status` |
| `Incorrect TXT record` / DNS 问题 | A 记录没生效或指向错 IP | `dig +short yourdomain.com` 核对 |
| `nginx: [emerg] cannot load certificate ... No such file` | 证书路径不对，或 `NGINX_SERVER_NAME` 与申请时的 `-d` 不一致 | 看 `deploy/certbot/conf/live/` 下真实目录名，两者必须完全一致 |
| 浏览器提示证书无效 | 只挂 `cert.pem` 没挂 `fullchain.pem` | 必须用 `fullchain.pem`，它包含中间证书链 |
| 续期成功但浏览器仍报旧证书 | nginx 没 reload | 续期命令末尾要接 `nginx -s reload` |
| `too many failed authorizations` | 反复重试触发 Let's Encrypt 速率限制（每域名每周 5 次失败） | 等一周，或先用 `--staging` 参数测试（签发的是不受信任的测试证书） |

**调试建议**：正式申请前先用 staging 环境跑通流程，避免浪费速率配额：

```bash
certbot certonly --staging --webroot -w /var/www/certbot -d yourdomain.com ...
```

---

## 六、国内服务器备案提示

在中国大陆境内的服务器上对公网提供网站服务，域名需要完成 ICP 备案，80/443 端口才会被放行。备案完成前：

- `.env` 里保持 `ROBOTS_NOINDEX=true`（默认值），避免被搜索引擎收录未备案站点；
- 备案号下发后填入 `ICP_NUMBER=`，前台页脚会自动显示（G8 需求项）。

备案流程本身不在本项目范围内，请咨询你的云服务商。
