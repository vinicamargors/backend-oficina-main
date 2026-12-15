#!/usr/bin/env bash
# Teste de restauracao: baixa o backup mais recente (ou usa o arquivo dado), restaura num Postgres descartavel
# e verifica as tabelas restauradas. Rodar na VM, a mao, pelo menos uma vez por mes.
# Uso: sudo /opt/autotec/deploy/restaurar-teste.sh [arquivo.dump]
set -euo pipefail

source /etc/autotec/vm.conf
set -a; source /etc/autotec/api.env; set +a

umask 077
dir="$(mktemp -d /var/tmp/restaura.XXXXXX)"
nome="restaura-teste-$$"
trap 'docker rm -f "$nome" >/dev/null 2>&1 || true; rm -rf "$dir"' EXIT

arq="${1:-}"
if [ -z "$arq" ]; then
  : "${BACKUP_BUCKET:?falta BACKUP_BUCKET no segredo do Vault}"
  ns="$(/opt/oci/bin/oci os ns get --auth instance_principal --query data --raw-output)"
  ultimo="$(/opt/oci/bin/oci os object list --auth instance_principal --namespace-name "$ns" --bucket-name "$BACKUP_BUCKET" \
    --prefix mecanify/ --all --query "max(data[?ends_with(name, '.dump')].name)" --raw-output)"
  [ -n "$ultimo" ] || { echo "nenhum backup no bucket" >&2; exit 1; }
  arq="$dir/ultimo.dump"
  /opt/oci/bin/oci os object get --auth instance_principal --namespace-name "$ns" --bucket-name "$BACKUP_BUCKET" \
    --name "$ultimo" --file "$arq" >/dev/null
  echo "restaurando $ultimo"
fi

docker run -d --name "$nome" -e POSTGRES_PASSWORD=teste postgres:17-alpine >/dev/null
for _ in $(seq 1 30); do docker exec "$nome" pg_isready -U postgres >/dev/null 2>&1 && break; sleep 1; done
sql() { docker exec -i "$nome" psql -U postgres -v ON_ERROR_STOP=1 "$@"; }
# O dump recria o schema public e usa os papeis e o schema "extensions" do Supabase; prepara o Postgres vazio para isso.
sql -c 'drop schema public cascade; create role anon nologin; create role authenticated nologin; create role service_role nologin;' >/dev/null
sql -c 'create schema extensions; create extension "uuid-ossp" schema extensions; create extension pgcrypto schema extensions;' >/dev/null

if ! docker exec -i "$nome" pg_restore --exit-on-error -U postgres -d postgres --no-owner --no-privileges < "$arq" 2> "$dir/erros.txt"; then
  echo "Falha na restauração:" >&2
  head -n 20 "$dir/erros.txt" >&2
  exit 1
fi

tabelas="public.empresas public.usuarios public.clientes public.veiculos public.ordens_servico public.os_itens public.audit_logs auth.users"
for t in $tabelas; do
  restaurado="$(sql -Atc "select count(*) from $t")"
  printf '%-28s restaurado=%s\n' "$t" "$restaurado"
done
