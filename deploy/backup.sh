#!/usr/bin/env bash
# Backup diario do banco (Fase 4.2): pg_dump -> Object Storage da Oracle. Roda pelo autotec-backup.timer (03:00 de Brasilia).
# Precisa no segredo do Vault: BACKUP_DB_URL (postgresql://... da conexao Session pooler do projeto) e BACKUP_BUCKET.
# Os 30 dias de retencao sao uma regra do proprio bucket (RUNBOOK, secao 6), nao deste script.
set -euo pipefail

source /etc/autotec/vm.conf
set -a; source /etc/autotec/api.env; set +a
: "${BACKUP_DB_URL:?falta BACKUP_DB_URL no segredo do Vault}"
: "${BACKUP_BUCKET:?falta BACKUP_BUCKET no segredo do Vault}"

umask 077
dia="$(date -u +%F)"
dir="$(mktemp -d /var/tmp/backup.XXXXXX)"
trap 'rm -rf "$dir"' EXIT
arq="$dir/mecanify-$dia.dump"
export PGURL="$BACKUP_DB_URL"
PG=(docker run --rm -i -e PGURL postgres:17-alpine)   # pg_dump precisa ser >= a versao do servidor (17); -e sem valor evita expor segredo em ps/cmdline

# public = os dados; auth = logins e senhas. Formato custom (-Fc): comprimido e restauravel por tabela.
"${PG[@]}" sh -c 'pg_dump "$PGURL" -Fc --no-owner --no-privileges -n public -n auth' > "$arq"

# Conferencia: um dump vazio ou cortado nao pode subir como se fosse backup bom.
"${PG[@]}" pg_restore --list < "$arq" > "$dir/lista.txt"
grep -q "TABLE DATA public empresas" "$dir/lista.txt" || { echo "dump sem a tabela empresas: abortado" >&2; exit 1; }
grep -q "TABLE DATA auth users" "$dir/lista.txt" || { echo "dump sem auth.users: abortado" >&2; exit 1; }

# Arquivos do Supabase Storage (o dump so tem o banco). A lista sai do proprio banco; o download usa a service key.
: "${SUPABASE_URL:?falta SUPABASE_URL}" "${SUPABASE_SERVICE_KEY:?falta SUPABASE_SERVICE_KEY}"
st="$dir/storage"; mkdir -p "$st"
"${PG[@]}" sh -c 'psql "$PGURL" -Atc "select bucket_id || chr(9) || name from storage.objects where name not like '"'"'%/.emptyFolderPlaceholder'"'"'"' > "$dir/objetos.tsv"
total=0
while IFS=$'\t' read -r bucket nome; do
  [ -n "$nome" ] || continue
  caminho="$(python3 -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.argv[1]))' "$nome")"
  mkdir -p "$st/$bucket/$(dirname "$nome")"
  curl -fsS -H "Authorization: Bearer $SUPABASE_SERVICE_KEY" -H "apikey: $SUPABASE_SERVICE_KEY" \
    "${SUPABASE_URL%/}/storage/v1/object/authenticated/$bucket/$caminho" -o "$st/$bucket/$nome"
  total=$((total + 1))
done < "$dir/objetos.tsv"
arq_st="$dir/mecanify-storage-$dia.tar.gz"
tar -czf "$arq_st" -C "$st" .
baixados="$(find "$st" -type f | wc -l)"
[ "$baixados" -eq "$total" ] || { echo "storage: $baixados de $total arquivos baixados: abortado" >&2; exit 1; }

ns="$(/opt/oci/bin/oci os ns get --auth instance_principal --query data --raw-output)"
for f in "$arq" "$arq_st"; do
  /opt/oci/bin/oci os object put --auth instance_principal --namespace-name "$ns" --bucket-name "$BACKUP_BUCKET" \
    --name "mecanify/$(basename "$f")" --file "$f" --force >/dev/null
  echo "backup ok: mecanify/$(basename "$f") ($(stat -c %s "$f") bytes)"
done
echo "storage: $total arquivos"

# O remote deve ser do tipo crypt, com o Google Drive como armazenamento subjacente.
# O arquivo de configuracao pertence ao root e fica fora do repositorio.
if [ -n "${BACKUP_DRIVE_REMOTE:-}" ]; then
  : "${RCLONE_CONFIG:?falta RCLONE_CONFIG para o backup no Google Drive}"
  command -v rclone >/dev/null || { echo "rclone nao instalado" >&2; exit 1; }
  tipo="$(rclone config show "${BACKUP_DRIVE_REMOTE%%:*}" | sed -n 's/^type = //p')"
  [ "$tipo" = "crypt" ] || { echo "O destino do Google Drive precisa ser um remote rclone crypt" >&2; exit 1; }
  rclone copyto "$arq" "${BACKUP_DRIVE_REMOTE%/}/mecanify-$dia.dump"
  rclone copyto "$arq_st" "${BACKUP_DRIVE_REMOTE%/}/mecanify-storage-$dia.tar.gz"
  # Mesma retencao do bucket: 30 dias.
  rclone delete --min-age 30d "${BACKUP_DRIVE_REMOTE%/}"
  echo "backup criptografado enviado ao Google Drive"
fi

# Limpeza do bot de WhatsApp: o controle de mensagens repetidas só precisa dos últimos dias. Falhar aqui não invalida o backup.
"${PG[@]}" sh -c 'psql "$PGURL" -Atc "delete from public.bot_mensagens_processadas where recebida_em < now() - interval '"'"'7 days'"'"'"' || echo "aviso: limpeza do bot falhou" >&2
