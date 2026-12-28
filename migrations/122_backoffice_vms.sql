-- Servidores no backoffice: cada VM da Oracle roda deploy/agente.py, que só faz chamadas de SAÍDA para cá.
-- Manda as métricas e recebe pedidos de uma lista fechada. Nenhuma porta abre e nenhum texto livre vira comando.
-- Idempotente.

CREATE TABLE IF NOT EXISTS public.admin_vms (
  nome      text PRIMARY KEY CHECK (nome ~ '^[A-Za-z0-9._-]{1,64}$'),
  dados     jsonb NOT NULL,
  visto_em  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.admin_vm_historico (
  vm        text NOT NULL REFERENCES public.admin_vms(nome) ON DELETE CASCADE,
  em        timestamptz NOT NULL,          -- arredondado em 5 min: uma linha por VM por intervalo
  cpu_pct   numeric, ram_pct numeric, disco_pct numeric,
  PRIMARY KEY (vm, em)
);

CREATE TABLE IF NOT EXISTS public.admin_vm_comandos (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  vm           text NOT NULL REFERENCES public.admin_vms(nome) ON DELETE CASCADE,
  acao         text NOT NULL,
  alvo         text,
  status       text NOT NULL DEFAULT 'PENDENTE' CHECK (status IN ('PENDENTE','EXECUTANDO','OK','FALHOU')),
  resultado    text,
  pedido_por   text NOT NULL,
  criado_em    timestamptz NOT NULL DEFAULT now(),
  iniciado_em  timestamptz,
  concluido_em timestamptz,
  -- A mesma lista existe no agente, que confere de novo.
  CONSTRAINT admin_vm_comandos_permitidos CHECK (
    (acao = 'reiniciar' AND alvo IS NOT NULL AND alvo IN ('api','web','whatsapp-bot','cloudflared'))
    OR (acao = 'logs' AND alvo IS NOT NULL AND alvo IN ('api','web','whatsapp-bot','cloudflared','deploy','backup','agente'))
    OR (acao IN ('atualizar','backup') AND alvo IS NULL)
  )
);
CREATE INDEX IF NOT EXISTS idx_admin_vm_comandos_vm ON public.admin_vm_comandos (vm, criado_em DESC);

ALTER TABLE public.admin_vms ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.admin_vm_historico ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.admin_vm_comandos ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.admin_vms, public.admin_vm_historico, public.admin_vm_comandos FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT ON public.admin_vms, public.admin_vm_historico, public.admin_vm_comandos TO service_role;

-- Painel: cria o pedido. Um reinício por vez no conjunto todo, para as duas VMs nunca caírem juntas.
CREATE OR REPLACE FUNCTION public.admin_vm_pedir(p_vm text, p_acao text, p_alvo text, p_por text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE v_id uuid;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('admin_vm_pedir'));
  IF NOT EXISTS (SELECT 1 FROM public.admin_vms WHERE nome = p_vm AND visto_em > now() - interval '2 minutes') THEN
    RAISE EXCEPTION 'Este servidor não está respondendo agora.';
  END IF;
  IF p_acao <> 'logs' AND EXISTS (
    SELECT 1 FROM public.admin_vm_comandos
     WHERE acao <> 'logs' AND status IN ('PENDENTE','EXECUTANDO') AND criado_em > now() - interval '5 minutes') THEN
    RAISE EXCEPTION 'Já existe uma ação em andamento num servidor. Espere terminar.';
  END IF;
  INSERT INTO public.admin_vm_comandos (vm, acao, alvo, pedido_por) VALUES (p_vm, p_acao, p_alvo, p_por) RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Agente: entrega as métricas e leva os pedidos. Cada pedido sai uma única vez, e o que ficou velho não é executado.
CREATE OR REPLACE FUNCTION public.admin_vm_sincronizar(p_vm text, p_dados jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE v_pedidos jsonb;
BEGIN
  IF pg_column_size(p_dados) > 65536 THEN RAISE EXCEPTION 'Métricas grandes demais.'; END IF;
  INSERT INTO public.admin_vms (nome, dados, visto_em) VALUES (p_vm, p_dados, now())
    ON CONFLICT (nome) DO UPDATE SET dados = excluded.dados, visto_em = excluded.visto_em;
  INSERT INTO public.admin_vm_historico (vm, em, cpu_pct, ram_pct, disco_pct)
    VALUES (p_vm, date_bin('5 minutes', now(), timestamptz '2026-01-01'),
            (p_dados->>'cpu_pct')::numeric, (p_dados->>'ram_pct')::numeric, (p_dados->>'disco_pct')::numeric)
    ON CONFLICT (vm, em) DO UPDATE SET cpu_pct = greatest(public.admin_vm_historico.cpu_pct, excluded.cpu_pct),
      ram_pct = greatest(public.admin_vm_historico.ram_pct, excluded.ram_pct), disco_pct = excluded.disco_pct;
  DELETE FROM public.admin_vm_historico WHERE vm = p_vm AND em < now() - interval '7 days';
  -- Log pode ter dado de cliente: não fica guardado.
  UPDATE public.admin_vm_comandos SET resultado = NULL
   WHERE vm = p_vm AND acao = 'logs' AND resultado IS NOT NULL AND criado_em < now() - interval '1 hour';
  UPDATE public.admin_vm_comandos SET status = 'FALHOU', concluido_em = now(), resultado = 'O servidor não pegou o pedido a tempo. Nada foi feito.'
   WHERE vm = p_vm AND status = 'PENDENTE' AND criado_em < now() - interval '2 minutes';
  WITH pegos AS (
    UPDATE public.admin_vm_comandos SET status = 'EXECUTANDO', iniciado_em = now()
     WHERE id IN (SELECT id FROM public.admin_vm_comandos WHERE vm = p_vm AND status = 'PENDENTE' ORDER BY criado_em LIMIT 5 FOR UPDATE SKIP LOCKED)
    RETURNING id, acao, alvo, criado_em)
  SELECT coalesce(jsonb_agg(jsonb_build_object('id', id, 'acao', acao, 'alvo', alvo) ORDER BY criado_em), '[]') INTO v_pedidos FROM pegos;
  RETURN v_pedidos;
END $$;

CREATE OR REPLACE FUNCTION public.admin_vm_concluir(p_vm text, p_id uuid, p_ok boolean, p_resultado text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
  UPDATE public.admin_vm_comandos SET status = CASE WHEN p_ok THEN 'OK' ELSE 'FALHOU' END, resultado = right(p_resultado, 60000), concluido_em = now()
   WHERE id = p_id AND vm = p_vm AND status = 'EXECUTANDO';
$$;

REVOKE ALL ON FUNCTION public.admin_vm_pedir(text,text,text,text), public.admin_vm_sincronizar(text,jsonb), public.admin_vm_concluir(text,uuid,boolean,text)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.admin_vm_pedir(text,text,text,text), public.admin_vm_sincronizar(text,jsonb), public.admin_vm_concluir(text,uuid,boolean,text)
  TO service_role;

-- Desfazer:
--   DROP FUNCTION public.admin_vm_pedir(text,text,text,text), public.admin_vm_sincronizar(text,jsonb), public.admin_vm_concluir(text,uuid,boolean,text);
--   DROP TABLE public.admin_vm_comandos, public.admin_vm_historico, public.admin_vms;
