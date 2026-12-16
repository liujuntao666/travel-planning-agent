FROM node:22-alpine AS build

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

ARG VITE_API_BASE=/api/v1
ENV VITE_API_BASE=$VITE_API_BASE

COPY . .
RUN npm run build

FROM nginx:1.27-alpine

# HTTPS 自签证书在容器启动时用 openssl 生成，镜像内不预置任何证书文件
RUN apk add --no-cache openssl

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY tls-entrypoint.sh /usr/local/bin/tls-entrypoint.sh
COPY --from=build /app/dist /usr/share/nginx/html
RUN chmod +x /usr/local/bin/tls-entrypoint.sh

EXPOSE 80 443

# 先补证书再交回 nginx 官方入口；证书存在时不做任何改动
ENTRYPOINT ["/usr/local/bin/tls-entrypoint.sh"]
CMD ["nginx", "-g", "daemon off;"]
