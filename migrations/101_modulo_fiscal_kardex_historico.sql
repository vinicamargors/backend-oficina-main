-- ============================================================================
-- Mecanify — Migration 101: Módulo Fiscal (NF-e / NFS-e), Kardex e Histórico OS
-- ============================================================================

-- 1. Expansão de configuracoes_empresa (dados fiscais do emitente)
ALTER TABLE public.configuracoes_empresa
  ADD COLUMN IF NOT EXISTS inscricao_municipal text,
  ADD COLUMN IF NOT EXISTS regime_tributario smallint NOT NULL DEFAULT 1, -- 1=Simples Nacional, 2=Simples Excesso, 3=Regime Normal
  ADD COLUMN IF NOT EXISTS cep text,
  ADD COLUMN IF NOT EXISTS logradouro text,
  ADD COLUMN IF NOT EXISTS numero_endereco text,
  ADD COLUMN IF NOT EXISTS complemento text,
  ADD COLUMN IF NOT EXISTS bairro text,
  ADD COLUMN IF NOT EXISTS cidade_ibge text,
  ADD COLUMN IF NOT EXISTS uf char(2),
  ADD COLUMN IF NOT EXISTS cnae_principal text DEFAULT '4520001',
  ADD COLUMN IF NOT EXISTS item_lista_servico text DEFAULT '14.01',
  ADD COLUMN IF NOT EXISTS serie_nfe integer NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS proximo_numero_nfe integer NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS serie_nfse text NOT NULL DEFAULT '1',
  ADD COLUMN IF NOT EXISTS proximo_numero_nfse integer NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS fiscal_provider text NOT NULL DEFAULT 'corvo',
  ADD COLUMN IF NOT EXISTS fiscal_provider_id text,
  ADD COLUMN IF NOT EXISTS certificado_validade date,
  ADD COLUMN IF NOT EXISTS certificado_titular text,
  ADD COLUMN IF NOT EXISTS fiscal_ambiente text NOT NULL DEFAULT 'HOMOLOGACAO'
    CHECK (fiscal_ambiente IN ('HOMOLOGACAO', 'PRODUCAO'));

-- 2. Expansão de clientes (campos estruturados exigidos pela SEFAZ/Prefeitura)
ALTER TABLE public.clientes
  ADD COLUMN IF NOT EXISTS cep text,
  ADD COLUMN IF NOT EXISTS logradouro text,
  ADD COLUMN IF NOT EXISTS numero_endereco text,
  ADD COLUMN IF NOT EXISTS complemento text,
  ADD COLUMN IF NOT EXISTS bairro text,
  ADD COLUMN IF NOT EXISTS cidade_ibge text,
  ADD COLUMN IF NOT EXISTS uf char(2),
  ADD COLUMN IF NOT EXISTS indicador_ie smallint NOT NULL DEFAULT 9; -- 1=Contribuinte, 2=Isento, 9=Não Contribuinte

-- 3. Notas Fiscais de Entrada (XMLs de compra de fornecedores)
CREATE TABLE IF NOT EXISTS public.notas_entrada (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  empresa_id uuid NOT NULL REFERENCES public.empresas(id) ON DELETE CASCADE,
  chave_acesso varchar(44) NOT NULL,
  numero text NOT NULL,
  serie text NOT NULL DEFAULT '1',
  fornecedor_cnpj varchar(14) NOT NULL,
  fornecedor_nome text NOT NULL,
  data_emissao timestamptz NOT NULL,
  valor_total numeric(12,2) NOT NULL DEFAULT 0,
  xml_conteudo text,
  importado_por uuid REFERENCES public.usuarios(id) ON DELETE SET NULL,
  os_origem_id uuid REFERENCES public.ordens_servico(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_notas_entrada_empresa_chave UNIQUE (empresa_id, chave_acesso)
);

CREATE INDEX IF NOT EXISTS idx_notas_entrada_empresa_data
  ON public.notas_entrada (empresa_id, data_emissao DESC);

-- 4. Expansão de estoque (dados fiscais da peça + atalho da última NF de entrada)
ALTER TABLE public.estoque
  ADD COLUMN IF NOT EXISTS ncm varchar(8),
  ADD COLUMN IF NOT EXISTS cest varchar(7),
  ADD COLUMN IF NOT EXISTS cfop_padrao varchar(4) DEFAULT '5405',
  ADD COLUMN IF NOT EXISTS csosn_cst varchar(4) DEFAULT '500',
  ADD COLUMN IF NOT EXISTS origem smallint NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS unidade varchar(6) NOT NULL DEFAULT 'UN',
  ADD COLUMN IF NOT EXISTS ean varchar(14),
  ADD COLUMN IF NOT EXISTS ultima_nota_entrada_id uuid REFERENCES public.notas_entrada(id) ON DELETE SET NULL;

-- 5. Kardex / Razão de Movimentações de Estoque (lastro fiscal N:N)
CREATE TABLE IF NOT EXISTS public.estoque_movimentacoes (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  empresa_id uuid NOT NULL REFERENCES public.empresas(id) ON DELETE CASCADE,
  estoque_id uuid NOT NULL REFERENCES public.estoque(id) ON DELETE RESTRICT,
  tipo text NOT NULL CHECK (tipo IN ('ENTRADA_NFE', 'ENTRADA_MANUAL', 'SAIDA_OS', 'ESTORNO_OS', 'AJUSTE')),
  quantidade numeric(12,3) NOT NULL,
  custo_unitario numeric(12,2),
  nota_entrada_id uuid REFERENCES public.notas_entrada(id) ON DELETE SET NULL,
  os_id uuid REFERENCES public.ordens_servico(id) ON DELETE SET NULL,
  os_item_id uuid REFERENCES public.os_itens(id) ON DELETE SET NULL,
  usuario_id uuid REFERENCES public.usuarios(id) ON DELETE SET NULL,
  observacao text,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_estoque_mov_empresa_item
  ON public.estoque_movimentacoes (empresa_id, estoque_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_estoque_mov_nota_entrada
  ON public.estoque_movimentacoes (nota_entrada_id)
  WHERE nota_entrada_id IS NOT NULL;

-- 6. Notas Fiscais Emitidas (NF-e de peças e NFS-e de serviços)
CREATE TABLE IF NOT EXISTS public.notas_fiscais (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  empresa_id uuid NOT NULL REFERENCES public.empresas(id) ON DELETE CASCADE,
  os_id uuid REFERENCES public.ordens_servico(id) ON DELETE SET NULL,
  cliente_id uuid REFERENCES public.clientes(id) ON DELETE SET NULL,
  tipo text NOT NULL CHECK (tipo IN ('NFE', 'NFSE')),
  ambiente text NOT NULL DEFAULT 'HOMOLOGACAO' CHECK (ambiente IN ('HOMOLOGACAO', 'PRODUCAO')),
  status text NOT NULL DEFAULT 'PROCESSANDO'
    CHECK (status IN ('RASCUNHO', 'PROCESSANDO', 'AUTORIZADA', 'REJEITADA', 'CANCELADA')),
  numero integer,
  serie text,
  chave_acesso varchar(50),
  codigo_verificacao text,
  protocolo text,
  valor_total numeric(12,2) NOT NULL DEFAULT 0,
  provider text NOT NULL DEFAULT 'corvo',
  provider_doc_id text,
  idempotency_key text UNIQUE,
  xml_conteudo text,
  pdf_storage_path text,
  motivo_rejeicao text,
  motivo_cancelamento text,
  emitido_por uuid REFERENCES public.usuarios(id) ON DELETE SET NULL,
  autorizada_em timestamptz,
  cancelada_em timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_notas_fiscais_empresa_data
  ON public.notas_fiscais (empresa_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_notas_fiscais_os
  ON public.notas_fiscais (empresa_id, os_id);

-- 7. Timeline de Atividades da OS (Histórico humano sem exposição de custos)
CREATE TABLE IF NOT EXISTS public.os_historico (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  empresa_id uuid NOT NULL REFERENCES public.empresas(id) ON DELETE CASCADE,
  os_id uuid NOT NULL REFERENCES public.ordens_servico(id) ON DELETE CASCADE,
  usuario_id uuid REFERENCES public.usuarios(id) ON DELETE SET NULL,
  autor_nome text NOT NULL,
  tipo text NOT NULL CHECK (tipo IN (
    'OS_ABERTA',
    'STATUS_ALTERADO',
    'MECANICO_ATRIBUIDO',
    'ITEM_ADICIONADO',
    'ITEM_EDITADO',
    'ITEM_REMOVIDO',
    'XML_IMPORTADO',
    'NFE_EMITIDA',
    'NFSE_EMITIDA',
    'NOTA_CANCELADA',
    'PAGAMENTO_CONFIRMADO'
  )),
  descricao text NOT NULL,
  detalhes jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_os_historico_empresa_os
  ON public.os_historico (empresa_id, os_id, created_at DESC);

-- 8. Segurança RLS (padrão fechado: acesso exclusivo via FastAPI service_role)
ALTER TABLE public.notas_entrada ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.estoque_movimentacoes ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.notas_fiscais ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.os_historico ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.notas_entrada FROM anon, authenticated;
REVOKE ALL ON public.estoque_movimentacoes FROM anon, authenticated;
REVOKE ALL ON public.notas_fiscais FROM anon, authenticated;
REVOKE ALL ON public.os_historico FROM anon, authenticated;

-- 9. Bucket privado para PDFs de NF-e (DANFE) e NFS-e
INSERT INTO storage.buckets (id, name, public)
VALUES ('notas-fiscais', 'notas-fiscais', false)
ON CONFLICT (id) DO NOTHING;
