FROM nginx:1.28.0-alpine
COPY services/web/nginx.conf /etc/nginx/conf.d/default.conf
COPY services/web/public/ /usr/share/nginx/html/
EXPOSE 8080
