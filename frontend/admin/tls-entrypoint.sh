#!/bin/sh
# 容器启动时的 TLS 自签证书引导：证书只落在容器内命名卷（默认 /etc/nginx/certs），
# 不进入镜像、不进入 Git，宿主机也不需要预置任何文件。
# 已存在且私钥匹配时直接跳过，因此 docker compose up -d 可反复执行。
set -eu

CERT_DIR="${TLS_CERT_DIR:-/etc/nginx/certs}"
CERT_CN="${TLS_CERT_CN:-localhost}"
TLS_DAYS="${TLS_CERT_DAYS:-825}"
CERT_FILE="$CERT_DIR/server.crt"
KEY_FILE="$CERT_DIR/server.key"

generate_cert() {
    mkdir -p "$CERT_DIR"
    echo "[tls] 未找到可用证书，生成自签证书（SAN: localhost / 127.0.0.1，有效期 ${TLS_DAYS} 天）"
    openssl req -x509 -nodes -newkey rsa:2048 -days "$TLS_DAYS" \
        -keyout "$KEY_FILE" -out "$CERT_FILE" \
        -subj "/C=CN/O=TravelPlanning/CN=${CERT_CN}" \
        -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" >/dev/null 2>&1
    chmod 600 "$KEY_FILE"
}

key_matches_cert() {
    [ -s "$CERT_FILE" ] && [ -s "$KEY_FILE" ] || return 1
    cert_modulus="$(openssl x509 -noout -modulus -in "$CERT_FILE" 2>/dev/null)" || return 1
    key_modulus="$(openssl rsa -noout -modulus -in "$KEY_FILE" 2>/dev/null)" || return 1
    [ -n "$cert_modulus" ] && [ "$cert_modulus" = "$key_modulus" ]
}

if key_matches_cert; then
    echo "[tls] 复用已有证书：$CERT_FILE"
else
    # 残留半套或损坏的文件直接清掉，避免 nginx 因证书与私钥不匹配启动失败
    rm -f "$CERT_FILE" "$KEY_FILE"
    generate_cert
fi

# 交回 nginx 官方入口脚本，保留其 envsubst 模板与权限初始化逻辑
exec /docker-entrypoint.sh "$@"
