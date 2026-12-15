-- Telefone único por oficina (antes: único no sistema todo, migration 104).
-- Permite o mesmo profissional em duas oficinas; o bot recusa o número ambíguo (modules/bot/service.py).
DROP INDEX IF EXISTS public.usuarios_telefone_uidx;
CREATE UNIQUE INDEX IF NOT EXISTS usuarios_empresa_telefone_uidx
    ON public.usuarios (empresa_id, telefone)
    WHERE ativo = true AND empresa_id IS NOT NULL AND telefone IS NOT NULL AND telefone <> '';

-- Rollback (só se não houver o mesmo telefone ativo em duas oficinas):
-- DROP INDEX IF EXISTS public.usuarios_empresa_telefone_uidx;
-- CREATE UNIQUE INDEX usuarios_telefone_uidx ON public.usuarios (telefone)
--     WHERE ativo = true AND empresa_id IS NOT NULL AND telefone IS NOT NULL AND telefone <> '';
