This directory is intentionally NOT mounted into the nginx container.

One exception, and it is a single FILE rather than the directory:
`conf.d/default.conf` is mounted at `/etc/nginx/conf.d/default.conf` to mask the
stock default site the official nginx image ships. See the note at the end of
this file and the header of that file for why.

Why
---
nginx performs no variable interpolation of its own. Writing
`${NGINX_SERVER_NAME}` directly into a file under `conf.d/` makes
`nginx -t` fail with:

    nginx: [emerg] host not found in upstream "${NGINX_SERVER_NAME}"

or simply never matches any request, depending on the directive.

The official nginx image solves this with a template mechanism: files in
`/etc/nginx/templates/*.template` are passed through `envsubst` at
container startup and the output is written to `/etc/nginx/conf.d/`.
Only environment variables that actually exist in the container are
substituted, so nginx runtime variables such as `$host`, `$uri` and
`$request_id` survive untouched.

Where the real config lives
---------------------------
    deploy/nginx/templates/app.conf.template   ->  site server blocks
    deploy/nginx/nginx.conf                    ->  main config (http{}, rate
                                                    limit zones, upstreams)

`nginx.conf` is mounted directly because it contains no environment
variable references. If you ever need one there, move that file into
`templates/` too and mount it at `/etc/nginx/templates/nginx.conf.template`
with `NGINX_ENVSUBST_OUTPUT_DIR=/etc/nginx`.

Generating the snippet for TLS
------------------------------
When you enable HTTPS you will create `deploy/nginx/snippets/kb-site.conf`
to share the location rules between the :80 and :443 blocks. See
`deploy/certbot/README.md` step 5.

The one mounted file: conf.d/default.conf
------------------------------------------
The official nginx image ships `/etc/nginx/conf.d/default.conf`, a server block
on :80 with `server_name localhost` that serves the stock welcome page. Because
`nginx.conf` does `include /etc/nginx/conf.d/*.conf` and the envsubst step writes
the rendered `app.conf` into that same directory, BOTH blocks load. Two blocks
claiming one listen address and server_name makes nginx ignore one and warn at
every start/reload:

    [warn] conflicting server name "localhost" on 0.0.0.0:80, ignored

Which block is ignored is decided by FILENAME order, so `app.conf` currently wins
and the site works -- by luck, not by design. Set `NGINX_SERVER_NAME` to a real
domain and `app.conf` stops claiming "localhost": the stock block then matches
those requests, visitors get the nginx welcome page and a stock `/50x.html`, and
the edge advertises itself as an uncustomised nginx.

The repository's `conf.d/default.conf` contains comments only, so mounting it over
the stock file removes that server block and the warning. A comment-only file is
valid configuration and passes `nginx -t`.

Mounting the whole DIRECTORY is not an option: envsubst writes `app.conf` into
`/etc/nginx/conf.d/` at container start, and a directory mount would hide the
generated file, leaving no site at all. Single-file-over-directory is the same
technique this repo already uses for `snippets/workers-low-memory.conf`.
