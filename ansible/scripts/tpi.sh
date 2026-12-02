#!/usr/bin/env bash
# Usage: tpi.sh <bmc-ip> <bmc-certificate-sha256> <bmc-user> <tpi arguments>...
set -euo pipefail

if [[ $# -lt 4 ]]; then
  echo "Usage: $(basename "$0") <bmc-ip> <bmc-certificate-sha256> <bmc-user> <tpi arguments>..." >&2
  exit 1
fi

host=$1 pin=$2 user=$3
shift 3

if [[ ! $pin =~ ^[0-9a-f]{64}$ ]]; then
  echo "Set turingpi_bmc_sha256 to the BMC certificate's SHA-256, see ansible/README.md." >&2
  exit 1
fi

# tpi accepts any certificate.
read_certificate='
import hashlib, socket, ssl, sys
context = ssl.create_default_context()
context.check_hostname = False
context.verify_mode = ssl.CERT_NONE
with socket.create_connection((sys.argv[1], 443), timeout=10) as connection:
    with context.wrap_socket(connection) as tls:
        print(hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest())
'
if ! presented=$(python3 -I -c "$read_certificate" "$host"); then
  echo "Could not read the certificate of the BMC at $host:443." >&2
  exit 1
fi
if [[ $presented != "$pin" ]]; then
  echo "The BMC at $host presented certificate $presented, not the pinned $pin." >&2
  exit 1
fi

# `security -w` prints a password with any byte outside printable ASCII as hex, which looks
# like a valid password. `-g` quotes it only when every byte is printable ASCII other than \.
if ! out=$(security find-generic-password -s turingpi-bmc -a "$user" -g 2>&1 >/dev/null); then
  echo "$out" >&2
  exit 1
fi
if [[ $out != 'password: "'?*'"' ]]; then
  echo "The $user password in the turingpi-bmc Keychain item must be non-empty printable ASCII without \\." >&2
  exit 1
fi
password=${out#'password: "'}

# tpi reads TPI_PORT, TPI_OUTPUT_JSON and proxy settings from the environment.
unset "${!TPI_@}" HTTPS_PROXY https_proxy HTTP_PROXY http_proxy ALL_PROXY all_proxy
TPI_USERNAME=$user TPI_PASSWORD=${password%'"'} exec tpi --host "$host" --port 443 "$@"
