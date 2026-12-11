#!/bin/sh
# Copy the TLS files into place with the owner and modes MySQL needs, then start MySQL.
# The bind-mounted files keep the host owner, so a 0600 key would not be readable by
# the mysql user; a private copy owned by mysql is.
set -eu

src="${CERT_SRC:-/run/certs}"
dest="${TLS_DIR:-/etc/mysql/tls}"

for name in ca.pem server-cert.pem server-key.pem; do
    if [ ! -r "${src}/${name}" ]; then
        echo "Missing ${src}/${name}. Run scripts/generate_certs.sh first." >&2
        exit 1
    fi
done

install -d -m 0750 -o mysql -g mysql "${dest}"
install -m 0644 -o mysql -g mysql "${src}/ca.pem" "${dest}/ca.pem"
install -m 0644 -o mysql -g mysql "${src}/server-cert.pem" "${dest}/server-cert.pem"
install -m 0600 -o mysql -g mysql "${src}/server-key.pem" "${dest}/server-key.pem"

exec "${REAL_ENTRYPOINT:-docker-entrypoint.sh}" "$@"