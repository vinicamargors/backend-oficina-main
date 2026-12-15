-- 111: agenda da oficina (chegadas, reservas de vaga, bloqueios, aberturas), configuração por empresa
-- e a função que grava um evento com trava atômica por empresa (usada pelo link público e pelo interno).
-- Aditiva; sem acesso para anon/authenticated (só o backend, via service_role). Rollback no fim.
BEGIN;

CREATE TABLE IF NOT EXISTS public.agenda_configuracoes (
  id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  empresa_id              uuid NOT NULL UNIQUE REFERENCES public.empresas(id) ON DELETE CASCADE,
  vagas                   int  NOT NULL DEFAULT 1 CHECK (vagas BETWEEN 1 AND 50),
  -- chaves "0".."6" (0 = domingo); horários HH:MM, fuso America/Sao_Paulo
  grade_semanal           jsonb NOT NULL DEFAULT '{
    "0": {"ativo": false, "inicio": "08:00", "fim": "12:00", "almoco_inicio": null, "almoco_fim": null},
    "1": {"ativo": true,  "inicio": "08:00", "fim": "18:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"},
    "2": {"ativo": true,  "inicio": "08:00", "fim": "18:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"},
    "3": {"ativo": true,  "inicio": "08:00", "fim": "18:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"},
    "4": {"ativo": true,  "inicio": "08:00", "fim": "18:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"},
    "5": {"ativo": true,  "inicio": "08:00", "fim": "18:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"},
    "6": {"ativo": true,  "inicio": "08:00", "fim": "12:00", "almoco_inicio": null, "almoco_fim": null}
  }'::jsonb,
  exibir_sabado           boolean NOT NULL DEFAULT true,
  exibir_domingo          boolean NOT NULL DEFAULT false,
  antecedencia_min_horas  int NOT NULL DEFAULT 2,
  janela_max_dias         int NOT NULL DEFAULT 45,
  trabalhar_feriados      boolean NOT NULL DEFAULT false,
  link_publico_ativo      boolean NOT NULL DEFAULT false,
  slug_publico            text UNIQUE CHECK (slug_publico ~ '^[a-z0-9-]{3,60}$'),
  mensagem_confirmacao    text,
  tv_token_hash           text UNIQUE,
  tv_ativo                boolean NOT NULL DEFAULT false,
  updated_at              timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.agenda_tipos_atendimento (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  empresa_id   uuid NOT NULL REFERENCES public.empresas(id) ON DELETE CASCADE,
  nome         text NOT NULL CHECK (char_length(nome) BETWEEN 2 AND 60),
  duracao_min  int  NOT NULL CHECK (duracao_min BETWEEN 15 AND 1440),
  ativo        boolean NOT NULL DEFAULT true,
  ordem        int NOT NULL DEFAULT 0,
  UNIQUE (empresa_id, nome)
);
CREATE INDEX IF NOT EXISTS agenda_tipos_empresa_idx ON public.agenda_tipos_atendimento (empresa_id, ordem);

CREATE TABLE IF NOT EXISTS public.agenda_eventos (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  empresa_id            uuid NOT NULL REFERENCES public.empresas(id) ON DELETE CASCADE,
  tipo                  text NOT NULL CHECK (tipo IN ('CHEGADA','RESERVA','BLOQUEIO','ABERTURA')),
  inicio                timestamptz NOT NULL,
  fim                   timestamptz NOT NULL,
  status                text NOT NULL DEFAULT 'CONFIRMADO'
                        CHECK (status IN ('CONFIRMADO','CHEGOU','CANCELADO','NAO_COMPARECEU','REVOGADO')),
  origem                text NOT NULL DEFAULT 'OFICINA' CHECK (origem IN ('OFICINA','LINK_PUBLICO')),
  cliente_nome          text,
  carro                 text,
  problema              text CHECK (char_length(problema) <= 500),
  telefone              text,
  placa                 text CHECK (placa ~ '^[A-Z0-9]{7}$'),
  tipo_atendimento_id   uuid REFERENCES public.agenda_tipos_atendimento(id) ON DELETE SET NULL,
  mecanico_id           uuid REFERENCES public.usuarios(id) ON DELETE SET NULL,
  cliente_id            uuid REFERENCES public.clientes(id) ON DELETE SET NULL,
  veiculo_id            uuid REFERENCES public.veiculos(id) ON DELETE SET NULL,
  os_id                 uuid REFERENCES public.ordens_servico(id) ON DELETE SET NULL,
  motivo                text,
  visto_por             uuid[] NOT NULL DEFAULT '{}',
  criado_por            uuid,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  CHECK (fim > inicio)
);
CREATE INDEX IF NOT EXISTS agenda_eventos_periodo_idx ON public.agenda_eventos (empresa_id, inicio, fim);
CREATE INDEX IF NOT EXISTS agenda_eventos_os_idx ON public.agenda_eventos (os_id) WHERE os_id IS NOT NULL;

-- Grava um evento sob trava por empresa. Ocupação = PICO de CHEGADA/RESERVA ativas simultâneas
-- dentro de [inicio, fim): a ocupação só sobe no início de algum evento, então basta medir em
-- p_evento.inicio e no início (cortado ao intervalo) de cada evento que sobrepõe.
CREATE OR REPLACE FUNCTION public.agenda_inserir_evento(
  p_empresa uuid, p_evento jsonb, p_vagas int, p_recusar_lotado boolean
) RETURNS jsonb
LANGUAGE plpgsql
SET search_path = public, pg_temp
AS $$
DECLARE
  v_ev    public.agenda_eventos;
  v_pico  int := 0;
  v_id    uuid;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext(p_empresa::text));

  v_ev := jsonb_populate_record(NULL::public.agenda_eventos, p_evento);

  IF p_recusar_lotado AND v_ev.tipo IN ('CHEGADA', 'RESERVA') THEN
    SELECT COALESCE(MAX(ocupadas), 0) INTO v_pico
    FROM (
      SELECT (
        SELECT count(*) FROM public.agenda_eventos e2
        WHERE e2.empresa_id = p_empresa
          AND e2.tipo IN ('CHEGADA', 'RESERVA')
          AND e2.status IN ('CONFIRMADO', 'CHEGOU')
          AND e2.inicio <= t.instante AND e2.fim > t.instante
      ) AS ocupadas
      FROM (
        SELECT v_ev.inicio AS instante
        UNION
        SELECT GREATEST(e.inicio, v_ev.inicio)
        FROM public.agenda_eventos e
        WHERE e.empresa_id = p_empresa
          AND e.tipo IN ('CHEGADA', 'RESERVA')
          AND e.status IN ('CONFIRMADO', 'CHEGOU')
          AND e.inicio < v_ev.fim AND e.fim > v_ev.inicio
      ) t
    ) x;

    IF v_pico >= p_vagas THEN
      RETURN jsonb_build_object('ok', false);
    END IF;
  END IF;

  INSERT INTO public.agenda_eventos (
    empresa_id, tipo, inicio, fim, status, origem, cliente_nome, carro, problema, telefone, placa,
    tipo_atendimento_id, mecanico_id, cliente_id, veiculo_id, os_id, motivo, criado_por
  ) VALUES (
    p_empresa, v_ev.tipo, v_ev.inicio, v_ev.fim,
    COALESCE(v_ev.status, 'CONFIRMADO'), COALESCE(v_ev.origem, 'OFICINA'),
    v_ev.cliente_nome, v_ev.carro, v_ev.problema, v_ev.telefone, v_ev.placa,
    v_ev.tipo_atendimento_id, v_ev.mecanico_id, v_ev.cliente_id, v_ev.veiculo_id, v_ev.os_id,
    v_ev.motivo, v_ev.criado_por
  ) RETURNING id INTO v_id;

  RETURN jsonb_build_object('ok', true, 'id', v_id);
END;
$$;
REVOKE ALL ON FUNCTION public.agenda_inserir_evento(uuid, jsonb, int, boolean) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.agenda_inserir_evento(uuid, jsonb, int, boolean) TO service_role;

ALTER TABLE public.agenda_configuracoes ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.agenda_tipos_atendimento ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.agenda_eventos ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.agenda_configuracoes FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.agenda_tipos_atendimento FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.agenda_eventos FROM PUBLIC, anon, authenticated;
GRANT ALL ON public.agenda_configuracoes, public.agenda_tipos_atendimento, public.agenda_eventos TO service_role;

-- Empresas existentes: configuração padrão e o tipo "Atendimento" de 60 min.
INSERT INTO public.agenda_configuracoes (empresa_id)
SELECT id FROM public.empresas
ON CONFLICT (empresa_id) DO NOTHING;

INSERT INTO public.agenda_tipos_atendimento (empresa_id, nome, duracao_min, ordem)
SELECT id, 'Atendimento', 60, 0 FROM public.empresas
ON CONFLICT (empresa_id, nome) DO NOTHING;

COMMIT;

-- ROLLBACK: DROP FUNCTION IF EXISTS public.agenda_inserir_evento(uuid, jsonb, int, boolean);
--           DROP TABLE IF EXISTS public.agenda_eventos, public.agenda_tipos_atendimento, public.agenda_configuracoes;
