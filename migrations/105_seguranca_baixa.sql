-- Migration 105: Hardening de segurança de criticidade BAIXA
-- Itens cobertos:
--   41 (X-9b6a2aa435): Restringir SELECT de avaliacoes_os no RLS por meu_cargo()
--   44 (F-4677679150): RPCs atômicas com FOR UPDATE para atualizar/remover itens de OS

-- ---------------------------------------------------------------------------
-- 1. RLS de avaliacoes_os: restringe leitura a DONO, FINANCEIRO, ATENDENTE e master
-- ---------------------------------------------------------------------------
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public' AND p.proname = 'minha_empresa'
    ) THEN
        IF EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = 'avaliacoes_os' AND policyname = 'tenant_select') THEN
            DROP POLICY tenant_select ON public.avaliacoes_os;
        END IF;
        CREATE POLICY tenant_select ON public.avaliacoes_os FOR SELECT TO authenticated
            USING (
                (empresa_id = public.minha_empresa() AND public.meu_cargo() IN ('DONO', 'FINANCEIRO', 'ATENDENTE'))
                OR public.meu_cargo() = 'master'
            );
    END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 2. RPC atômica: atualizar_item_os_atomico (FOR UPDATE em OS, item e estoque)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.atualizar_item_os_atomico(
    p_os_id uuid,
    p_item_id uuid,
    p_empresa_id uuid,
    p_campos jsonb
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
    v_os_status text;
    v_item public.os_itens%ROWTYPE;
    v_nova_qtd integer;
    v_diff integer;
    v_est_qtd integer;
    v_atualizado public.os_itens%ROWTYPE;
BEGIN
    SELECT status INTO v_os_status
    FROM public.ordens_servico
    WHERE id = p_os_id AND empresa_id = p_empresa_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'OS_NAO_ENCONTRADA';
    END IF;

    IF v_os_status IN ('PAGO', 'FINALIZADO') THEN
        RAISE EXCEPTION 'OS_BLOQUEADA:%', v_os_status;
    END IF;

    SELECT * INTO v_item
    FROM public.os_itens
    WHERE id = p_item_id AND os_id = p_os_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'ITEM_NAO_ENCONTRADO';
    END IF;

    IF (p_campos ? 'quantidade') AND v_item.estoque_id IS NOT NULL THEN
        v_nova_qtd := (p_campos->>'quantidade')::integer;
        v_diff := v_nova_qtd - COALESCE(v_item.quantidade, 0);
        IF v_diff <> 0 THEN
            SELECT quantidade INTO v_est_qtd
            FROM public.estoque
            WHERE id = v_item.estoque_id AND empresa_id = p_empresa_id
            FOR UPDATE;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'ESTOQUE_NAO_ENCONTRADO';
            END IF;

            IF v_diff > 0 AND COALESCE(v_est_qtd, 0) < v_diff THEN
                RAISE EXCEPTION 'ESTOQUE_INSUFICIENTE';
            END IF;

            UPDATE public.estoque
            SET quantidade = COALESCE(quantidade, 0) - v_diff
            WHERE id = v_item.estoque_id AND empresa_id = p_empresa_id;
        END IF;
    END IF;

    UPDATE public.os_itens
    SET
        tipo = COALESCE(p_campos->>'tipo', tipo),
        nome_item = COALESCE(p_campos->>'nome_item', nome_item),
        quantidade = COALESCE((p_campos->>'quantidade')::integer, quantidade),
        custo_unitario = CASE WHEN p_campos ? 'custo_unitario' THEN (p_campos->>'custo_unitario')::numeric ELSE custo_unitario END,
        venda_unitario = CASE WHEN p_campos ? 'venda_unitario' THEN (p_campos->>'venda_unitario')::numeric ELSE venda_unitario END
    WHERE id = p_item_id AND os_id = p_os_id
    RETURNING * INTO v_atualizado;

    RETURN jsonb_build_object(
        'item', to_jsonb(v_atualizado),
        'diff_qtd', COALESCE(v_diff, 0),
        'estoque_id', v_item.estoque_id,
        'custo_unitario', v_item.custo_unitario,
        'nome_anterior', v_item.nome_item,
        'qtd_anterior', v_item.quantidade
    );
END;
$$;

-- ---------------------------------------------------------------------------
-- 3. RPC atômica: remover_item_os_atomico (FOR UPDATE em OS, item e estoque)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.remover_item_os_atomico(
    p_os_id uuid,
    p_item_id uuid,
    p_empresa_id uuid
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
DECLARE
    v_os_status text;
    v_item public.os_itens%ROWTYPE;
BEGIN
    SELECT status INTO v_os_status
    FROM public.ordens_servico
    WHERE id = p_os_id AND empresa_id = p_empresa_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'OS_NAO_ENCONTRADA';
    END IF;

    IF v_os_status IN ('PAGO', 'FINALIZADO') THEN
        RAISE EXCEPTION 'OS_BLOQUEADA:%', v_os_status;
    END IF;

    SELECT * INTO v_item
    FROM public.os_itens
    WHERE id = p_item_id AND os_id = p_os_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'ITEM_NAO_ENCONTRADO';
    END IF;

    IF v_item.estoque_id IS NOT NULL AND COALESCE(v_item.quantidade, 0) > 0 THEN
        PERFORM 1 FROM public.estoque
        WHERE id = v_item.estoque_id AND empresa_id = p_empresa_id
        FOR UPDATE;

        UPDATE public.estoque
        SET quantidade = COALESCE(quantidade, 0) + v_item.quantidade
        WHERE id = v_item.estoque_id AND empresa_id = p_empresa_id;
    END IF;

    DELETE FROM public.os_itens WHERE id = p_item_id AND os_id = p_os_id;

    RETURN to_jsonb(v_item);
END;
$$;

REVOKE ALL ON FUNCTION public.atualizar_item_os_atomico(uuid, uuid, uuid, jsonb) FROM anon, authenticated;
REVOKE ALL ON FUNCTION public.remover_item_os_atomico(uuid, uuid, uuid) FROM anon, authenticated;
