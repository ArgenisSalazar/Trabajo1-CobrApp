# ============================================================
#  CobrApp — Dashboard Web Dockerfile
#  Nginx sirviendo el panel de pagos en tiempo real
# ============================================================

FROM nginx:alpine

COPY index.html /usr/share/nginx/html/index.html
COPY nginx.conf /etc/nginx/conf.d/default.conf

EXPOSE 80

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD wget -qO /dev/null http://localhost/ || exit 1
