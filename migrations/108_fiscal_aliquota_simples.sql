-- Alíquota do Simples Nacional (%) usada no cadastro da empresa na Corvo. NULL = padrão 6%.
ALTER TABLE public.configuracoes_empresa
  ADD COLUMN IF NOT EXISTS aliquota_simples numeric(5,2);
