-- 116: bot de WhatsApp para a equipe (Baileys + FastAPI). Plano: docs/backlog/TO DO/PLANO_IMPLEMENTACAO_BOT_WHATSAPP.md
-- ADITIVA: só cria tabelas, função e extensões novas. Não lê nem altera nenhum dado existente.
-- Sem acesso para anon/authenticated (só o backend, via service_role). Rollback no fim.
-- 114 e 115 já estão em uso nos worktrees (feriados); conferir o próximo número livre antes de aplicar.
BEGIN;

CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS pg_trgm  WITH SCHEMA extensions;
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA extensions;

-- Sessão e contexto por colaborador. telefone = chave DDD + 8 últimos dígitos (ex.: 1199998888), nunca o JID cru.
CREATE TABLE IF NOT EXISTS public.bot_sessoes (
  telefone              text PRIMARY KEY,
  empresa_id            uuid NOT NULL REFERENCES public.empresas(id) ON DELETE CASCADE,
  usuario_id            uuid NOT NULL REFERENCES public.usuarios(id) ON DELETE CASCADE,
  os_em_foco_id         uuid REFERENCES public.ordens_servico(id) ON DELETE SET NULL,
  os_em_foco_expira_em  timestamptz,
  estado                text NOT NULL DEFAULT 'OCIOSO' CHECK (estado IN (
                          'OCIOSO',
                          'AGUARDANDO_ESCOLHA_CLIENTE',
                          'AGUARDANDO_DADOS_ABERTURA',
                          'AGUARDANDO_CONFIRMACAO_OS',
                          'AGUARDANDO_ESCOLHA_OS',
                          'AGUARDANDO_CONFIRMACAO_ITENS',
                          'AGUARDANDO_CONFIRMACAO_STATUS')),
  rascunho_payload      jsonb NOT NULL DEFAULT '{}'::jsonb,
  rascunho_expira_em    timestamptz,
  ultima_ajuda_em       timestamptz,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_bot_sessoes_empresa ON public.bot_sessoes (empresa_id);

-- Idempotência (o Baileys pode reentregar) e contagem de mensagens por minuto.
CREATE TABLE IF NOT EXISTS public.bot_mensagens_processadas (
  wamid        text PRIMARY KEY,
  telefone     text NOT NULL,
  acao_tomada  text NOT NULL DEFAULT 'processando',
  recebida_em  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_bot_msg_recebida_em ON public.bot_mensagens_processadas (recebida_em);
CREATE INDEX IF NOT EXISTS idx_bot_msg_telefone_recebida ON public.bot_mensagens_processadas (telefone, recebida_em DESC);

-- Consumo de IA por oficina (teto diário e painel do admin).
CREATE TABLE IF NOT EXISTS public.bot_consumo_ia (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  empresa_id          uuid NOT NULL REFERENCES public.empresas(id) ON DELETE CASCADE,
  usuario_id          uuid REFERENCES public.usuarios(id) ON DELETE SET NULL,
  tipo_entrada        text NOT NULL CHECK (tipo_entrada IN ('texto','audio','imagem')),
  intencao_detectada  text,
  tokens_entrada      integer DEFAULT 0,
  tokens_saida        integer DEFAULT 0,
  latencia_ms         integer DEFAULT 0,
  sucesso             boolean NOT NULL DEFAULT true,
  created_at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_bot_consumo_empresa_data ON public.bot_consumo_ia (empresa_id, created_at DESC);

-- Busca de cliente por similaridade de nome, sem acento; uma linha por veículo.
-- shortcut: varre os clientes da oficina (sem índice trigram); criar índice GIN se alguma oficina passar de ~50 mil clientes.
CREATE OR REPLACE FUNCTION public.bot_buscar_clientes(
  p_empresa uuid, p_termo text, p_limite int DEFAULT 5, p_corte real DEFAULT 0.3
) RETURNS TABLE (cliente_id uuid, cliente_nome text, veiculo_id uuid, placa text, modelo text, score real)
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path = public, extensions
AS $$
  SELECT c.id, c.nome, v.id, v.placa, v.modelo,
         word_similarity(lower(unaccent(p_termo)), lower(unaccent(c.nome))) AS score
    FROM public.clientes c
    JOIN public.veiculos v ON v.cliente_id = c.id AND v.empresa_id = p_empresa
   WHERE c.empresa_id = p_empresa
     AND word_similarity(lower(unaccent(p_termo)), lower(unaccent(c.nome))) >= p_corte
   ORDER BY score DESC, c.nome
   LIMIT p_limite
$$;

ALTER TABLE public.bot_sessoes ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.bot_mensagens_processadas ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.bot_consumo_ia ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.bot_sessoes, public.bot_mensagens_processadas, public.bot_consumo_ia FROM PUBLIC, anon, authenticated;
GRANT ALL ON public.bot_sessoes, public.bot_mensagens_processadas, public.bot_consumo_ia TO service_role;
REVOKE ALL ON FUNCTION public.bot_buscar_clientes(uuid, text, int, real) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.bot_buscar_clientes(uuid, text, int, real) TO service_role;

COMMIT;

-- ROLLBACK (as extensões podem ficar):
--   DROP FUNCTION IF EXISTS public.bot_buscar_clientes(uuid, text, int, real);
--   DROP TABLE IF EXISTS public.bot_consumo_ia, public.bot_mensagens_processadas, public.bot_sessoes;
