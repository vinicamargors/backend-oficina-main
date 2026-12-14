-- 107: status ORCAMENTO_RECUSADO + funções atômicas de recusar/reabrir/varrer orçamentos vencidos (90 dias).
-- Plano: docs/backlog/TO DO/PLANO_ORCAMENTO_RECUSADO.md. Aditiva e compatível com o app atual; rollback no fim.
-- Estoque: só itens com estoque_id são devolvidos/baixados; peça avulsa, mão de obra e terceirizado nunca mexem nele.
BEGIN;

ALTER TABLE public.ordens_servico ADD COLUMN IF NOT EXISTS orcamento_desde timestamptz;

ALTER TABLE public.ordens_servico DROP CONSTRAINT IF EXISTS ordens_servico_status_check;
ALTER TABLE public.ordens_servico ADD CONSTRAINT ordens_servico_status_check
  CHECK (status IN ('ORCAMENTO','AGUARDANDO_PECA','EXECUCAO','FINALIZADO','PAGO','ORCAMENTO_RECUSADO'));

CREATE OR REPLACE FUNCTION public.recusar_orcamento(p_os uuid, p_empresa uuid, p_usuario uuid, p_autor text, p_motivo text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE st text;
BEGIN
  SELECT status INTO st FROM ordens_servico WHERE id = p_os AND empresa_id = p_empresa FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'OS_NAO_ENCONTRADA'; END IF;
  IF st <> 'ORCAMENTO' THEN RAISE EXCEPTION 'OS_NAO_E_ORCAMENTO'; END IF;

  UPDATE estoque e SET quantidade = e.quantidade + s.qtd
    FROM (SELECT estoque_id, sum(quantidade)::integer AS qtd FROM os_itens
           WHERE os_id = p_os AND estoque_id IS NOT NULL GROUP BY estoque_id) s
   WHERE e.id = s.estoque_id AND e.empresa_id = p_empresa;

  UPDATE ordens_servico SET status = 'ORCAMENTO_RECUSADO' WHERE id = p_os;
  INSERT INTO os_historico (empresa_id, os_id, usuario_id, autor_nome, tipo, descricao)
  VALUES (p_empresa, p_os, p_usuario, left(coalesce(p_autor, 'Sistema'), 120), 'STATUS_ALTERADO',
          left('Orçamento recusado. ' || coalesce(p_motivo, ''), 400));
  RETURN jsonb_build_object('status', 'sucesso');
END $$;

CREATE OR REPLACE FUNCTION public.reabrir_orcamento(p_os uuid, p_empresa uuid, p_usuario uuid, p_autor text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE st text; it record;
BEGIN
  SELECT status INTO st FROM ordens_servico WHERE id = p_os AND empresa_id = p_empresa FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'OS_NAO_ENCONTRADA'; END IF;
  IF st <> 'ORCAMENTO_RECUSADO' THEN RAISE EXCEPTION 'OS_NAO_ESTA_RECUSADA'; END IF;

  -- baixar_estoque lança ESTOQUE_INSUFICIENTE:<saldo>; a transação inteira volta e a OS segue recusada
  FOR it IN SELECT estoque_id, sum(quantidade)::integer AS qtd FROM os_itens
             WHERE os_id = p_os AND estoque_id IS NOT NULL GROUP BY estoque_id LOOP
    PERFORM baixar_estoque(it.estoque_id, p_empresa, it.qtd);
  END LOOP;

  UPDATE ordens_servico SET status = 'ORCAMENTO', orcamento_desde = now() WHERE id = p_os;
  INSERT INTO os_historico (empresa_id, os_id, usuario_id, autor_nome, tipo, descricao)
  VALUES (p_empresa, p_os, p_usuario, left(coalesce(p_autor, 'Sistema'), 120), 'STATUS_ALTERADO', 'Orçamento reaberto.');
  RETURN jsonb_build_object('status', 'sucesso');
END $$;

CREATE OR REPLACE FUNCTION public.recusar_orcamentos_vencidos() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE o record; n integer := 0;
BEGIN
  FOR o IN SELECT id, empresa_id FROM ordens_servico
            WHERE status = 'ORCAMENTO' AND coalesce(orcamento_desde, data_abertura) < now() - interval '90 days' LOOP
    BEGIN
      PERFORM recusar_orcamento(o.id, o.empresa_id, NULL, 'Sistema', 'Sem resposta por mais de 90 dias.');
      n := n + 1;
    EXCEPTION WHEN OTHERS THEN
      NULL;  -- OS mudou de status no meio da varredura: a próxima rodada reavalia
    END;
  END LOOP;
  RETURN n;
END $$;

-- Excluir OS recusada não devolve estoque de novo: o saldo já voltou ao recusar.
CREATE OR REPLACE FUNCTION public.deletar_os_com_estorno(p_os uuid, p_empresa uuid, p_motivo text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE os_row ordens_servico%ROWTYPE;
BEGIN
  SELECT * INTO os_row FROM ordens_servico WHERE id = p_os AND empresa_id = p_empresa FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'OS_NAO_ENCONTRADA'; END IF;

  IF os_row.status <> 'ORCAMENTO_RECUSADO' THEN
    UPDATE estoque e SET quantidade = e.quantidade + s.qtd
      FROM (SELECT estoque_id, sum(quantidade)::integer AS qtd FROM os_itens
             WHERE os_id = p_os AND estoque_id IS NOT NULL GROUP BY estoque_id) s
     WHERE e.id = s.estoque_id AND e.empresa_id = p_empresa;
  END IF;

  DELETE FROM os_itens WHERE os_id = p_os;
  DELETE FROM ordens_servico WHERE id = p_os AND empresa_id = p_empresa;
  INSERT INTO audit_logs (tabela, operacao, registro_id, empresa_id, dados_antes)
  VALUES ('ordens_servico', 'DELETE', p_os::text, p_empresa, to_jsonb(os_row) || jsonb_build_object('motivo_exclusao', p_motivo));
  RETURN jsonb_build_object('status', 'sucesso');
END $$;

REVOKE ALL ON FUNCTION public.recusar_orcamento(uuid, uuid, uuid, text, text), public.reabrir_orcamento(uuid, uuid, uuid, text),
  public.recusar_orcamentos_vencidos() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.recusar_orcamento(uuid, uuid, uuid, text, text), public.reabrir_orcamento(uuid, uuid, uuid, text),
  public.recusar_orcamentos_vencidos() TO service_role;

COMMIT;

-- Rollback (só se nenhuma OS estiver ORCAMENTO_RECUSADO; senão reabra antes):
--   BEGIN;
--   (restaurar deletar_os_com_estorno da 100_esquema_sp.sql)
--   DROP FUNCTION public.recusar_orcamento(uuid, uuid, uuid, text, text), public.reabrir_orcamento(uuid, uuid, uuid, text),
--     public.recusar_orcamentos_vencidos();
--   ALTER TABLE public.ordens_servico DROP CONSTRAINT ordens_servico_status_check;
--   ALTER TABLE public.ordens_servico ADD CONSTRAINT ordens_servico_status_check
--     CHECK (status IN ('ORCAMENTO','AGUARDANDO_PECA','EXECUCAO','FINALIZADO','PAGO'));
--   ALTER TABLE public.ordens_servico DROP COLUMN orcamento_desde;
--   COMMIT;
