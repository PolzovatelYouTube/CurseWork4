#!/bin/sh
set -e
case "${RUNTIME_PREPARATION:-full}" in
  database) python manage.py prepare_runtime --database-only ;;
  static) python manage.py collectstatic --noinput ;;
  none) ;;
  full) python manage.py prepare_runtime ;;
  *) echo "Unknown RUNTIME_PREPARATION mode" >&2; exit 1 ;;
esac
exec "$@"
