# Shared by backup.sh and restore.sh. Expects "set -euo pipefail".

# DIRECT_DATABASE_URL in the form that the PostgreSQL tools read.
pg_url() {
  local url="${DIRECT_DATABASE_URL:?DIRECT_DATABASE_URL must be set}"
  echo "${url/postgresql+psycopg:\/\//postgresql:\/\/}"
}

# The same server with another database name: postgresql://user:pw@host/NAME?options
pg_url_for() {
  local url rest options=""
  url="$(pg_url)"
  case "${url}" in *\?*) options="?${url#*\?}"; url="${url%%\?*}" ;; esac
  rest="${url#postgresql://}"
  echo "postgresql://${rest%%/*}/$1${options}"
}

pg_database_name() {
  local url
  url="$(pg_url)"
  url="${url%%\?*}"
  echo "${url##*/}"
}

# Writes the plain dump of a .dump or .dump.enc file to $2.
decrypt_to() {
  case "$1" in
    *.enc)
      : "${BACKUP_ENCRYPTION_KEY:?BACKUP_ENCRYPTION_KEY must be set to read an encrypted backup}"
      openssl enc -d -aes-256-cbc -pbkdf2 -pass env:BACKUP_ENCRYPTION_KEY -in "$1" -out "$2" ||
        { echo "This backup cannot be decrypted. Is BACKUP_ENCRYPTION_KEY the right one?" >&2; return 1; }
      ;;
    *) cp "$1" "$2" ;;
  esac
}
