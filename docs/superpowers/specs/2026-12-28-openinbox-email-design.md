# E-mail próprio com OpenInbox (entrega 1 do módulo de notificações)

**Data:** 2026-12-28 · **Status:** aprovado em 28/12/2026
**Origem:** documento "Módulo de Notificações e Infraestrutura de E-mail" + conversa de 28/12/2026.

## Objetivo

Parar de usar (e de pagar) o Zoho. As caixas `@mecanify.com.br` passam para o OpenInbox, na conta Cloudflare do
Mecanify, com acesso em `https://mail.mecanify.com.br`. De quebra, o domínio fica autorizado a enviar pelos
provedores que o módulo de notificações vai usar.

**Não pode acontecer:** perder e-mail, perder o histórico do Zoho ou ficar sem acesso a uma conta crítica
(Cloudflare, GitHub, OCI, Supabase) porque o código de login foi para uma caixa fora do ar.

**Fora do escopo:** alterar o código do OpenInbox, IMAP (Outlook/Apple Mail), disparo em massa, WhatsApp.

## Situação encontrada em 28/12/2026

- MX no Zoho; SPF só com o Zoho; DKIM do Zoho; sem DMARC. Nenhum registro de Resend ou Brevo.
- Email Routing da Cloudflare desligado, R2 desligado, conta ainda sem endereço `workers.dev`.
- `mail.mecanify.com.br` livre.
- O backend já envia por Resend (alertas ao fundador) e Brevo (convite de avaliação), com remetente padrão
  `nao-responder@`. Sem chave do Brevo nem SMTP, o convite de avaliação só vai para o log e é dado como enviado.
- Não verificado: quais chaves existem no Vault e qual SMTP o Supabase Auth usa.

## Caminhos considerados

| Caminho | Vantagem | Custo |
| --- | --- | --- |
| **A. Virar direto, com rede de proteção (escolhido)** | Sai do Zoho já; volta possível em minutos | OpenInbox é beta e já recebe e-mail real |
| B. Testar antes em outro domínio | Menor risco | Adia a saída do Zoho |

O fundador escolheu o A, com R2 ativado.

## Desenho

| Endereço | Tipo |
| --- | --- |
| `vinicius@` | Caixa principal, dona da instalação; recebe também o que chegar em endereço inexistente (catch-all) |
| `contato@` | Alias de `vinicius@` |
| `comercial@`, `suporte@` | Caixas separadas, com o mesmo usuário por enquanto |
| `nao-responder@` | Caixa; remetente do sistema. Nome já usado no código (o documento original dizia `nao-responda@`) |

- **Envio das caixas:** Resend (100/dia grátis). **Envio do sistema:** Brevo (300/dia grátis). Um não gasta o limite do outro.
- **Anexos:** R2. Sem ele, anexos de mensagens acima de 950 KB são descartados.
- **Cópia de segurança:** todas as caixas encaminham para um Gmail do fundador.
- **Acesso:** senha + verificação em duas etapas do próprio OpenInbox. Sem Cloudflare Access na frente: ele pode
  mandar código por e-mail, justamente para a caixa que estaria trancada.
- **Rastreamento de abertura e adição automática de domínios:** desligados.
- **Atualizações:** manuais, pelo workflow "Sync upstream", depois de ler as notas da versão.

### O que a cópia no Gmail não cobre

Quem encaminha é o próprio OpenInbox, depois de gravar a mensagem. Se ele falhar, ou se marcar a mensagem como
spam, **a cópia não sai**. Por isso a proteção contra ficar trancado é outra: antes da virada, as contas críticas
precisam de um segundo fator que não dependa de e-mail (aplicativo autenticador + códigos de recuperação salvos).

## Ordem de execução

**F** = fundador (contas, senhas, chaves e cartão nunca passam pelo chat) · **C** = Claude.

### Antes da virada
1. **F** Ativar autenticador e guardar códigos de recuperação em Cloudflare, GitHub, OCI, Supabase, registro do domínio e gateways.
2. **F** Exportar o histórico do Zoho (todas as caixas e pastas) e confirmar que os arquivos abrem.
3. **F** Conferir se o Zoho tem outras caixas ou aliases além de `contato@`.
4. **F** Criar conta no Resend e no Brevo; ativar o R2 (pede cartão).
5. **F** Cadastrar o Gmail da cópia em Email Routing → Destination addresses e clicar no link de confirmação.
6. **C** Conferir de novo o DNS contra a cópia no fim deste documento.

### Instalação e virada (horário calmo)
7. **F** Clicar em "Deploy to Cloudflare" no repositório do OpenInbox; deixar a cópia no GitHub como privada.
8. **F** Colar o token da Cloudflare (se possível, limitado à zona `mecanify.com.br`) e guardar a chave de recuperação no gerenciador de senhas.
9. **F** Criar a conta dona como `vinicius@` e confirmar a troca do MX. **A virada acontece aqui:** o instalador apaga
   o MX do Zoho sozinho, logo depois de criar a conta.
10. **F** Na sequência, sem pausa: criar o alias `contato@` e definir `vinicius@` como catch-all. Até isso ser feito, o
    OpenInbox **recusa** e-mail para `contato@`.
11. **F** Criar as outras caixas, ligar a cópia no Gmail em cada uma, a verificação em duas etapas e o R2.
12. **F** Abrir o app em `mail.mecanify.com.br` e conectar o Resend. O SPF é mesclado, mantendo o Zoho por enquanto.
13. **C** Conferir MX, um único SPF, DKIM, DMARC `p=none` e o site, o app e o admin no ar.

### Validação
14. **F** De um Gmail, escrever para os cinco endereços; responder de cada caixa. Critério: tudo chega, as respostas caem
    na caixa de entrada e o Gmail mostra SPF, DKIM e DMARC como PASS.
15. **F** Enviar um anexo de cerca de 5 MB nos dois sentidos. Pedir um código de login real em `contato@`.
16. **F** Importar o histórico do Zoho e comparar a contagem de mensagens por pasta.

### Sistema
17. **F** Autenticar o domínio no Brevo, sem criar um segundo SPF. **C** confere os registros.
18. **F** Pôr `BREVO_API_KEY` no Vault e configurar o SMTP do Brevo no Supabase Auth.
19. Testar um convite de avaliação e uma recuperação de senha reais.

### Encerramento do Zoho (2 a 3 semanas depois)
Só cancelar quando tudo abaixo for verdade:
- nenhuma falha de recebimento ou envio no período;
- nenhuma mensagem nova no Zoho desde a virada, ou as que chegaram já importadas;
- nada mais usa o SMTP do Zoho (Supabase Auth, variáveis `SMTP_*` do Vault).

Depois: **C** remove, com autorização, `include:zohomail.com` do SPF, o DKIM `zmail._domainkey` e o TXT
`zoho-verification`; **F** cancela o plano.

## Se der errado

- **Uma caixa parou:** criar na Cloudflare uma regra de Email Routing do endereço direto para o Gmail. Ela passa por fora do OpenInbox.
- **Voltar para o Zoho:** desligar o Email Routing, recriar os MX abaixo e conferir o SPF. O plano fica pago até o encerramento.
- **Dados apagados por engano:** o D1 volta a qualquer ponto dos últimos 7 dias. Além disso, fazer uma exportação por mês (`BACKUP.md` do OpenInbox).

### Registros de e-mail antes da virada

| Tipo | Nome | Valor | Prioridade |
| --- | --- | --- | --- |
| MX | `mecanify.com.br` | `mx.zoho.com` | 10 |
| MX | `mecanify.com.br` | `mx2.zoho.com` | 20 |
| MX | `mecanify.com.br` | `mx3.zoho.com` | 50 |
| TXT | `mecanify.com.br` | `v=spf1 include:zohomail.com ~all` | |
| TXT | `mecanify.com.br` | `zoho-verification=zb47979575.zmverify.zoho.com` | |
| TXT | `zmail._domainkey` | `v=DKIM1; k=rsa; p=MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCbNUyrCkp4H6QhZiBlzIMcCbOHxEZ5JMZcpCWmOkpL9jZxhBU7QmcfIIHtsbx4BQCGccW1aC/oZVR3roowCKSxCNWivOJTsu1oGCty/EcZaJtMDFPSVQ82EjgjvUpieE3LEot6sf04rBlkOYwr2ym9GzO2g3sEKUQJQV5qI8ZrOwIDAQAB` | |

## Próximas entregas (cada uma terá o próprio design)

Decisões já aprovadas:
1. **Sininho:** avisos diários agrupados às 8h; avaliação de até 3 estrelas e OS atribuída na hora. O mecânico não vê valores; ponto só para o dono.
2. **E-mail:** resumo na segunda às 7h30 para dono e financeiro, barras em HTML puro, canais escolhidos por pessoa e link para desativar.
3. **Push:** ativado por botão; estoque crítico, avaliação baixa e OS atribuída.

- **OS antigas:** só contam as que entrarem em `FINALIZADO` depois da ativação do módulo. As anteriores ficam fora dos alertas
  e do resumo; o dono recebe um único aviso com link para revisá-las. Não dá para garantir quais foram recebidas, então nada é marcado como `PAGO` automaticamente.
- **Duas VMs:** o timer roda nas duas; todo envio é reservado no banco antes de sair, para não duplicar.
- **Fora por enquanto:** certificado A1 e WhatsApp.
