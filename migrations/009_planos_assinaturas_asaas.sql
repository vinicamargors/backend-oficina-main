-- Mecanify — Catálogo parametrizado de planos, período de teste grátis (30 dias) e cobrança recorrente (Asaas).

CREATE TABLE IF NOT EXISTS public.planos (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug              text NOT NULL UNIQUE,
    nome              text NOT NULL,
    descricao         text,
    valor_mensal      numeric(10,2) NOT NULL CHECK (valor_mensal >= 0),
    valor_anual       numeric(10,2) CHECK (valor_anual >= 0),

    dias_gratis       integer NOT NULL DEFAULT 30 CHECK (dias_gratis >= 0),
    dias_carencia     integer NOT NULL DEFAULT 5  CHECK (dias_carencia >= 0),

    max_funcionarios  integer CHECK (max_funcionarios IS NULL OR max_funcionarios >= 1),
    max_notas_mes     integer DEFAULT 0 CHECK (max_notas_mes IS NULL OR max_notas_mes >= 0),
    max_os_mes        integer CHECK (max_os_mes IS NULL OR max_os_mes >= 1),

    recursos          jsonb NOT NULL DEFAULT '{}'::jsonb,

    ativo             boolean NOT NULL DEFAULT true,
    visivel_publico   boolean NOT NULL DEFAULT true,
    padrao_onboarding boolean NOT NULL DEFAULT false,
    ordem_exibicao    integer NOT NULL DEFAULT 0,

    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_planos_padrao_onboarding
    ON public.planos (padrao_onboarding) WHERE padrao_onboarding = true;

ALTER TABLE public.planos ENABLE ROW LEVEL SECURITY;

INSERT INTO public.planos (
    slug, nome, descricao, valor_mensal, valor_anual,
    dias_gratis, dias_carencia, max_funcionarios, max_notas_mes, max_os_mes,
    recursos, ativo, visivel_publico, padrao_onboarding, ordem_exibicao
) VALUES
(
    'basico',
    'Básico',
    'Gestão completa de Pátio, OS, Clientes, Estoque e Financeiro.',
    49.99, 499.90, 30, 5, 5, 0, NULL,
    '{"emissao_nfe": false, "bot_whatsapp": false, "ia_audio": false, "bi_financeiro": true, "ponto_gps": true}'::jsonb,
    true, true, true, 1
),
(
    'pro',
    'PRO',
    'Tudo do Básico + Emissão de NF-e/NFS-e, Bot WhatsApp e mais usuários.',
    129.99, 1299.90, 30, 5, 15, 50, NULL,
    '{"emissao_nfe": true, "bot_whatsapp": true, "ia_audio": false, "bi_financeiro": true, "ponto_gps": true}'::jsonb,
    true, true, false, 2
),
(
    'ultra',
    'ULTRA',
    'Equipe ilimitada, alto volume fiscal, Bot WhatsApp e IA de Áudio.',
    219.99, 2199.90, 30, 5, NULL, 200, NULL,
    '{"emissao_nfe": true, "bot_whatsapp": true, "ia_audio": true, "bi_financeiro": true, "ponto_gps": true}'::jsonb,
    true, true, false, 3
),
(
    'fundador',
    'Fundador / Parceiro',
    'Plano interno de cortesia sem limites e sem cobrança.',
    0.00, 0.00, 0, 30, NULL, NULL, NULL,
    '{"emissao_nfe": true, "bot_whatsapp": true, "ia_audio": true, "bi_financeiro": true, "ponto_gps": true}'::jsonb,
    true, false, false, 99
)
ON CONFLICT (slug) DO NOTHING;

-- Remove restrição legada ('basico','profissional') para aceitar catálogo dinâmico ('pro','ultra','fundador',...).
DO $$
DECLARE
    con_name text;
BEGIN
    SELECT c.conname INTO con_name
    FROM pg_constraint c
    JOIN pg_class t ON c.conrelid = t.oid
    JOIN pg_namespace n ON t.relnamespace = n.oid
    WHERE n.nspname = 'public'
      AND t.relname = 'assinaturas'
      AND c.contype = 'c'
      AND pg_get_constraintdef(c.oid) ILIKE '%plano%';
    IF con_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE public.assinaturas DROP CONSTRAINT %I', con_name);
    END IF;
END $$;

ALTER TABLE public.assinaturas
    ADD COLUMN IF NOT EXISTS plano_id uuid REFERENCES public.planos(id),
    ADD COLUMN IF NOT EXISTS plano_proximo_id uuid REFERENCES public.planos(id),
    ADD COLUMN IF NOT EXISTS ciclo text NOT NULL DEFAULT 'MENSAL' CHECK (ciclo IN ('MENSAL', 'ANUAL')),
    ADD COLUMN IF NOT EXISTS limites_override jsonb NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS gateway_provedor text,
    ADD COLUMN IF NOT EXISTS gateway_customer_id text,
    ADD COLUMN IF NOT EXISTS gateway_subscription_id text,
    ADD COLUMN IF NOT EXISTS cancelamento_agendado boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS motivo_cancelamento text,
    ADD COLUMN IF NOT EXISTS detalhes_cancelamento jsonb,
    ADD COLUMN IF NOT EXISTS cancelado_em timestamptz;

-- Garante que todas as oficinas já existentes (inclusive Autotec Racing) entrem em 'fundador' até decisão caso a caso no master.
INSERT INTO public.assinaturas (empresa_id, plano, plano_id, status, valor_mensal, ciclo, inicio)
SELECT e.id, 'fundador', p.id, 'ATIVA', 0, 'MENSAL', CURRENT_DATE
FROM public.empresas e
CROSS JOIN (SELECT id FROM public.planos WHERE slug = 'fundador' LIMIT 1) p
ON CONFLICT (empresa_id) DO NOTHING;

UPDATE public.assinaturas a
SET plano = 'fundador',
    plano_id = p.id,
    status = 'ATIVA',
    valor_mensal = 0,
    updated_at = now()
FROM public.planos p
WHERE p.slug = 'fundador'
  AND (a.plano_id IS NULL OR a.plano IN ('basico', 'profissional'));

-- Trigger de onboarding: lê o plano padrão (padrao_onboarding = true) e aplica 30 dias grátis em TESTE.
CREATE OR REPLACE FUNCTION public.fn_assinatura_padrao() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = public
AS $$
DECLARE
    p RECORD;
    dias int;
BEGIN
    SELECT id, slug, valor_mensal, dias_gratis
    INTO p
    FROM public.planos
    WHERE ativo = true AND padrao_onboarding = true
    LIMIT 1;

    dias := COALESCE(p.dias_gratis, 30);

    INSERT INTO public.assinaturas (
        empresa_id, plano, plano_id, status, valor_mensal, ciclo, inicio, fim
    ) VALUES (
        NEW.id,
        COALESCE(p.slug, 'basico'),
        p.id,
        'TESTE',
        COALESCE(p.valor_mensal, 0),
        'MENSAL',
        CURRENT_DATE,
        CURRENT_DATE + dias
    )
    ON CONFLICT (empresa_id) DO NOTHING;

    RETURN NEW;
END $$;

-- Evolução de assinatura_pagamentos para suportar múltiplos ciclos e idempotência por gateway_payment_id.
ALTER TABLE public.assinatura_pagamentos
    DROP CONSTRAINT IF EXISTS assinatura_pagamentos_assinatura_id_competencia_key;

ALTER TABLE public.assinatura_pagamentos
    ADD COLUMN IF NOT EXISTS gateway_payment_id text,
    ADD COLUMN IF NOT EXISTS forma_pagamento text,
    ADD COLUMN IF NOT EXISTS checkout_url text,
    ADD COLUMN IF NOT EXISTS ciclo text;

CREATE UNIQUE INDEX IF NOT EXISTS uq_assinatura_pagamentos_gateway_payment_id
    ON public.assinatura_pagamentos (gateway_payment_id)
    WHERE gateway_payment_id IS NOT NULL;
