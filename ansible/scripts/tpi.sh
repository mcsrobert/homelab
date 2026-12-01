#!/usr/bin/env bash
# Usage: tpi.sh <bmc-ip> <bmc-certificate-sha256> <bmc-user> <tpi arguments>...
set -euo pipefail

host=$1 pin=$2 user=$3
shift 3

if [[ ! $pin =~ ^[0-9a-f]{64}$ ]]; then
  echo "Set turingpi_bmc_sha256 to the BMC certificate's SHA-256, see ansible/README.md." >&2
  exit 1
fi

# tpi accepts any certificate.
presented=$(openssl s_client -connect "$host:443" </dev/null 2>/dev/null |
  openssl x509 -outform DER 2>/dev/null | shasum -a 256 | cut -d ' ' -f 1)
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

TPI_USERNAME=$user TPI_PASSWORD=${password%'"'} exec tpi --host "$host" "$@"
