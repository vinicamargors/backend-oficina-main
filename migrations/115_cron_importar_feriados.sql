-- 115: importação anual de feriados. pg_cron chama a Edge Function importar-feriados (supabase/functions/importar-feriados)
-- em 2 de janeiro, 06:00 UTC (03:00 em Brasília). A função importa o ano corrente e os 2 seguintes (upsert, idempotente).
-- Aplicada em produção em 15/12/2026. A função precisa estar publicada com verify_jwt desligado: ela se autentica pelo
-- cabeçalho x-cron-secret, conferido no banco por feriados_cron_ok (o segredo é gerado aqui e fica só no vault).
create extension if not exists pg_cron;
create extension if not exists pg_net with schema extensions;

select vault.create_secret(encode(extensions.gen_random_bytes(32), 'hex'), 'feriados_cron', 'Cabeçalho x-cron-secret da Edge Function importar-feriados')
where not exists (select 1 from vault.secrets where name = 'feriados_cron');

create or replace function public.feriados_cron_ok(p text) returns boolean
language sql security definer set search_path = '' as $$
  select exists (select 1 from vault.decrypted_secrets where name = 'feriados_cron' and decrypted_secret = p);
$$;
revoke all on function public.feriados_cron_ok(text) from public, anon, authenticated;
grant execute on function public.feriados_cron_ok(text) to service_role;

select cron.schedule(
  'importar-feriados-anual',
  '0 6 2 1 *',
  $cron$
  select net.http_post(
    url := 'https://uyoiauhiorvwwdkjyofs.supabase.co/functions/v1/importar-feriados',
    headers := jsonb_build_object('Content-Type', 'application/json',
      'x-cron-secret', (select decrypted_secret from vault.decrypted_secrets where name = 'feriados_cron')),
    body := '{}'::jsonb,
    timeout_milliseconds := 150000
  );
  $cron$
);

-- Rollback: select cron.unschedule('importar-feriados-anual'); drop function public.feriados_cron_ok(text);
--           delete from vault.secrets where name = 'feriados_cron';
