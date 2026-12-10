FROM mysql:8.4

COPY --chmod=0644 docker/initdb/02_create_app_user.sh \
    /docker-entrypoint-initdb.d/02_create_app_user.sh
