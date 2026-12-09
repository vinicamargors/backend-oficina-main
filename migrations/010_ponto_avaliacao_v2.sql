-- Revisão de Ponto Eletrônico (bate_ponto), E-mail de Clientes e Avaliação em 3 Categorias + Envio Automático/Manual

-- 1. Controle individual de quem bate ponto e média inicial NULL (sem nota fictícia)
ALTER TABLE public.usuarios
    ADD COLUMN IF NOT EXISTS bate_ponto boolean;

UPDATE public.usuarios
SET bate_ponto = (cargo NOT IN ('DONO', 'master'))
WHERE bate_ponto IS NULL;

ALTER TABLE public.usuarios
    ALTER COLUMN bate_ponto SET DEFAULT true,
    ALTER COLUMN bate_ponto SET NOT NULL,
    ALTER COLUMN estrelas_media DROP DEFAULT;

UPDATE public.usuarios
SET estrelas_media = NULL
WHERE COALESCE(total_avaliacoes, 0) = 0;

-- 2. E-mail opcional no cadastro de clientes (envio manual de avaliação via Brevo)
ALTER TABLE public.clientes
    ADD COLUMN IF NOT EXISTS email text;

-- 3. Rastreamento de pagamento, envio e validade (7 dias) da avaliação na OS
ALTER TABLE public.ordens_servico
    ADD COLUMN IF NOT EXISTS pago_em timestamptz,
    ADD COLUMN IF NOT EXISTS avaliacao_enviada_em timestamptz,
    ADD COLUMN IF NOT EXISTS avaliacao_expira_em timestamptz,
    ADD COLUMN IF NOT EXISTS avaliacao_canal text;

UPDATE public.ordens_servico
SET pago_em = COALESCE(data_fechamento, updated_at, now())
WHERE status = 'PAGO' AND pago_em IS NULL;

-- 4. Avaliação em 3 categorias (Serviço, Atendimento, Prazo de entrega) e média precisa na OS
ALTER TABLE public.avaliacoes_os
    ADD COLUMN IF NOT EXISTS nota_servico integer CHECK (nota_servico BETWEEN 1 AND 5),
    ADD COLUMN IF NOT EXISTS nota_atendimento integer CHECK (nota_atendimento BETWEEN 1 AND 5),
    ADD COLUMN IF NOT EXISTS nota_prazo integer CHECK (nota_prazo BETWEEN 1 AND 5);

ALTER TABLE public.avaliacoes_os
    ALTER COLUMN nota TYPE numeric(3,2) USING nota::numeric(3,2);

-- 5. Trigger de média do mecânico: retorna NULL quando não houver avaliações (nunca 5.0 nem 0)
CREATE OR REPLACE FUNCTION public.fn_atualizar_media_avaliacoes_mecanico()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    alvo uuid;
    qtd integer;
    media numeric;
BEGIN
    FOR alvo IN SELECT DISTINCT x FROM (VALUES (NEW.mecanico_id), (OLD.mecanico_id)) t(x)
    LOOP
        IF alvo IS NOT NULL THEN
            SELECT count(*)::integer, round(avg(nota)::numeric, 1)
            INTO qtd, media
            FROM public.avaliacoes_os
            WHERE mecanico_id = alvo;

            UPDATE public.usuarios
            SET estrelas_media = CASE WHEN COALESCE(qtd, 0) = 0 THEN NULL ELSE media END,
                total_avaliacoes = COALESCE(qtd, 0)
            WHERE id = alvo;
        END IF;
    END LOOP;
    RETURN NULL;
END $$;
