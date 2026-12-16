-- 117: onboarding em botões da oficina nova. `empresas.onboarding_pendente` marca quem acabou de se cadastrar
-- (as empresas existentes ficam false e nunca veem o onboarding); `configuracoes_empresa.tipo_oficina` guarda o ramo
-- escolhido, que semeia tipos de atendimento e categorias de estoque só no momento do onboarding.
ALTER TABLE public.empresas ADD COLUMN IF NOT EXISTS onboarding_pendente boolean NOT NULL DEFAULT false;
ALTER TABLE public.configuracoes_empresa
  ADD COLUMN IF NOT EXISTS tipo_oficina text CHECK (tipo_oficina IN ('MECANICA','FUNILARIA','ESTETICA','ELETRICA','VARIAS'));

-- Rollback: ALTER TABLE public.configuracoes_empresa DROP COLUMN tipo_oficina;
--           ALTER TABLE public.empresas DROP COLUMN onboarding_pendente;
