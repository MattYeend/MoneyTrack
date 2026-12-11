#!/usr/bin/env bash
# Create a private certificate authority and a MySQL server certificate.
#
#   scripts/generate_certs.sh [output-folder]      (default: certs)
#   EXTRA_SAN="DNS:mysql.internal,IP:10.0.0.5" scripts/generate_certs.sh
#
# Produces ca.pem (public), server-cert.pem (public), server-key.pem (secret) and
# ca-key.pem (secret). The server certificate names `db` (the Compose service) and
# `localhost`. After generating, move ca-key.pem somewhere offline: it is only needed
# to issue new server certificates.
set -euo pipefail

out="${1:-certs}"
extra_san="${EXTRA_SAN:-}"
days_ca=1825
days_server=365

if [[ -e "${out}/ca-key.pem" || -e "${out}/server-key.pem" ]]; then
    echo "Refusing to overwrite existing keys in ${out}/. Remove them first." >&2
    exit 1
fi

umask 077
mkdir -p "${out}"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT

san="DNS:db,DNS:localhost"
[[ -n "${extra_san}" ]] && san="${san},${extra_san}"

# Certificate authority
openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days "${days_ca}" \
    -subj "/CN=MoneyTrack private CA" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -keyout "${out}/ca-key.pem" -out "${out}/ca.pem" 2>/dev/null

# Server key and signing request
openssl req -new -newkey rsa:3072 -nodes -sha256 \
    -subj "/CN=db" \
    -keyout "${out}/server-key.pem" -out "${work}/server.csr" 2>/dev/null

cat > "${work}/server.ext" <<EXT
basicConstraints=CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=${san}
EXT

openssl x509 -req -sha256 -days "${days_server}" \
    -in "${work}/server.csr" -CA "${out}/ca.pem" -CAkey "${out}/ca-key.pem" \
    -CAcreateserial -CAserial "${work}/ca.srl" -extfile "${work}/server.ext" \
    -out "${out}/server-cert.pem" 2>/dev/null

# Public certificates may be read by the containers; keys stay private.
chmod 0644 "${out}/ca.pem" "${out}/server-cert.pem"
chmod 0600 "${out}/ca-key.pem" "${out}/server-key.pem"

openssl verify -CAfile "${out}/ca.pem" "${out}/server-cert.pem" >/dev/null
echo "Created ${out}/ca.pem, server-cert.pem, server-key.pem and ca-key.pem"
echo "Server certificate names: ${san}"
echo "Move ${out}/ca-key.pem offline. Never commit anything in ${out}/."