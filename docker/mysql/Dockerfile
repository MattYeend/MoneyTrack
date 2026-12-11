FROM mysql:8.4@sha256:32e5836cf9530d670b55a27114f647c7d6bca27efacb87b47f83b41e7362c378

COPY --chmod=0644 docker/initdb/02_create_app_user.sh \
    /docker-entrypoint-initdb.d/02_create_app_user.sh
