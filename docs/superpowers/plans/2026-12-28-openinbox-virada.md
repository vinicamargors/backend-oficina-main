# Virada do e-mail: Zoho → OpenInbox — passo a passo

> **Para agentes:** plano operacional, feito com o fundador na tela. Os passos **F** são só dele: nunca peça senha, token ou
> chave no chat. Os passos **C** são do Claude: leitura livre; escrita no DNS só com autorização na hora.

**Objetivo:** `@mecanify.com.br` recebendo e enviando pelo OpenInbox em `https://mail.mecanify.com.br`, com o Zoho pronto para ser cancelado.
**Como:** instalação pelo botão oficial na conta Cloudflare do Mecanify (Worker + D1 + R2); caixas enviam pelo Resend, sistema pelo Brevo.
**Design:** `docs/superpowers/specs/2026-12-28-openinbox-email-design.md` (inclui os registros do Zoho para desfazer).
**Versão lida:** OpenInbox 1.0.0, commit `c48c55f`. Os nomes de botão abaixo vêm desse código; as telas de outros serviços podem variar.

## Regras

- Não cancelar o Zoho antes da Etapa 7.
- Um único registro SPF no domínio, sempre. Um único DMARC, em `p=none`.
- Durante a virada (Etapa 3), não pedir código de login nem recuperação de senha em nenhum serviço.
- Escolher um horário calmo, no computador, sem pressa para as Etapas 3 e 4 na mesma sessão.

## O que mais pode dar errado

| Situação | O que evita |
| --- | --- |
| Código de login do Cloudflare preso na caixa que parou | Passo 1.1 |
| `contato@` recusando e-mail logo após a virada | Passos 3.7 e 3.8, sem pausa |
| Outro endereço do Zoho esquecido | Passo 1.3 e catch-all (3.8) |
| E-mail legítimo caindo em Spam, sem cópia no Gmail | Passo 5.5 e a rotina da Etapa 7 |
| Alguém ainda enviando pelo Zoho quando ele for cancelado | Passo 7.3 |

---

## Etapa 1 — Preparação (sem risco; pode ser em outro dia)

- [ ] **1.1 F — Segundo fator sem e-mail.** Em Cloudflare, GitHub, Oracle, Supabase, registro do domínio e gateways (Asaas/Stripe): ativar aplicativo autenticador e guardar os códigos de recuperação no gerenciador de senhas.
  *Pronto quando:* você sai e entra de novo no Cloudflare usando só senha + aplicativo.
- [ ] **1.2 F — Exportar o Zoho.** Configurações → Importar/Exportar: todas as pastas, inclusive Enviados.
  *Pronto quando:* o `.zip` está no computador e um `.eml` de dentro abre. Anote o número de mensagens por pasta.
- [ ] **1.3 F — Listar endereços do Zoho.** Caixas, aliases e grupos além de `contato@`. Se houver outros em uso, avise antes da Etapa 3.
- [ ] **1.4 F — Resend.** Criar conta e uma API key com **Full access** (a "Sending only" não configura o domínio). Guardar no gerenciador.
- [ ] **1.5 F — Brevo.** Criar conta e concluir a ativação. Não configurar o domínio ainda.
- [ ] **1.6 F — R2.** Cloudflare → R2 → ativar (pede cartão; 10 GB grátis). Não criar bucket.
- [ ] **1.7 F — Gmail da cópia.** Cloudflare → `mecanify.com.br` → Email → Email Routing → Destination addresses: adicionar o Gmail e clicar no link que chega nele. **Se a tela oferecer ativar o Email Routing ou trocar o MX, não aceite.**
  *Pronto quando:* o endereço aparece como **Verified**.
- [ ] **1.8 F — Workers.** Abrir Cloudflare → Workers & Pages uma vez. Isso cria o endereço `workers.dev` da conta, que ainda não existe.
- [ ] **1.9 C — Conferência.** MX ainda no Zoho e iguais ao design, Gmail verificado, R2 ativo, `mail.mecanify.com.br` livre.

**Só passe para a Etapa 2 com os nove itens marcados.**

## Etapa 2 — Instalar (ainda não mexe no e-mail)

- [ ] **2.1 F** Em `https://github.com/sums001/OpenInbox`, clicar em **Deploy to Cloudflare**, manter os nomes (`openinbox`), deixar o repositório **privado** e clicar em **Deploy**.
- [ ] **2.2 F** Abrir o endereço `workers.dev` do Worker. Deve aparecer a página de instalação.
- [ ] **2.3 F** **Create token** → o Cloudflare abre com as permissões preenchidas. Em *Zone Resources*, escolher só `mecanify.com.br`, se a tela permitir. Não definir validade: o OpenInbox usa esse token continuamente. Criar e copiar.
- [ ] **2.4 F** Colar em **Paste it here** → **Connect**.
- [ ] **2.5 F** Aparece **Save your recovery key now**. Salvar no gerenciador de senhas **e** em **Download**. Ela não aparece de novo.
  *Pronto quando:* as checagens da página estão verdes e a chave está salva em dois lugares.

> Dá para parar aqui: o e-mail continua no Zoho.

## Etapa 3 — Virada

- [ ] **3.1 C** Conferir o DNS mais uma vez e confirmar que app, site e admin respondem.
- [ ] **3.2 F** Em **Create your admin email**: domínio `mecanify.com.br`, endereço `vinicius`, seu nome, senha nova e forte, e a chave de recuperação.
- [ ] **3.3 F** Marcar **Yes, move mail for mecanify.com.br to OpenInbox**.
- [ ] **3.4 F** ⚠️ **Create and set up.** O MX do Zoho é apagado aqui.
- [ ] **3.5 F** Esperar os quatro itens verdes (Email Routing, rota, DMARC, verificação). Se parar em erro: **Retry**. Se falhar três vezes, ir para "Desfazer".
- [ ] **3.6 F** Na tela **All your domains**: **Skip for now** (o endereço `mail.` vem no passo 4.1, sem incluir outros domínios).
- [ ] **3.7 F** Na hora: **Admin → Inboxes → `vinicius@` → Aliases** → adicionar `contato`.
- [ ] **3.8 F** Na hora: **Admin → Domains → `mecanify.com.br` → Catch-all** → **Deliver to vinicius@mecanify.com.br**.
- [ ] **3.9 F** De um Gmail, escrever para `contato@`. *Pronto quando:* chega em `vinicius@`.
- [ ] **3.10 C** Conferir MX só da Cloudflare, um SPF, um DMARC e app, site e admin no ar.

## Etapa 4 — Completar as caixas

- [ ] **4.1 F** **Admin → Domains → Use your own address for the web app** → `mail`. Depois, em **Admin → Settings → App address**, conferir `https://mail.mecanify.com.br`. O certificado pode levar alguns minutos.
- [ ] **4.2 F** Entrar pelo endereço novo. **Settings → Security → Set up two-factor** e salvar os códigos de recuperação.
- [ ] **4.3 F** **Admin → Inboxes → New inbox**: `comercial`, `suporte` e `nao-responder`, com você como membro em cada uma.
- [ ] **4.4 F** **Admin → Integrations → Attachment storage**: criar o bucket e ligar. *Pronto quando:* aparece **Attachments are on**.
- [ ] **4.5 F** **Admin → Settings → Forwarding addresses**: o Gmail deve estar verificado. Em **Settings → Forwarding**, escolher cada uma das quatro caixas no seletor, marcar o Gmail e salvar.
- [ ] **4.6 F** **Admin → Integrations**: conectar o **Resend** com a key do passo 1.4. O DNS é escrito sozinho.
  *Pronto quando:* o domínio aparece como **Verified**. Se ficou "Not set up", clicar em **Set up sending**.
- [ ] **4.7 C** Conferir o DKIM do Resend e que o SPF principal continua único.

## Etapa 5 — Testar

- [ ] **5.1 F** Do Gmail, escrever para `vinicius@`, `contato@`, `comercial@`, `suporte@`, `nao-responder@` e `teste123@` (catch-all). Os seis chegam.
- [ ] **5.2 F** Responder de `vinicius@`, `contato@`, `comercial@` e `suporte@`. No Gmail: caixa de entrada, e em **Mostrar original**, SPF, DKIM e DMARC como **PASS**.
- [ ] **5.3 F** Mandar um anexo de cerca de 5 MB nos dois sentidos e abrir o recebido.
- [ ] **5.4 F** Pedir um código real por e-mail em um serviço cadastrado com `contato@`.
- [ ] **5.5 F** Conferir **Spam** em todas as caixas. Se algo legítimo caiu lá, criar em **Settings → Filters** uma regra para o remetente com **Never send to Spam**.
- [ ] **5.6 F** Descompactar o arquivo do Zoho e importar os `.eml` em **Settings → Import / Export**, na caixa `vinicius@`. Tudo entra como lido, em Arquivo. Fazer primeiro com 5 mensagens, depois com o resto, e comparar com a contagem do passo 1.2.

## Etapa 6 — E-mails do sistema (Brevo)

- [ ] **6.1 F** Brevo → Domínios → autenticar `mecanify.com.br` pelo modo manual e me mandar os registros que ele pedir (são públicos, não são segredo). Não aceitar a configuração automática: ela pode criar SPF ou DMARC repetido.
- [ ] **6.2 C** Dizer quais criar. O DMARC já existe, então o do Brevo não entra como segundo registro. Com a sua autorização, eu crio no DNS.
- [ ] **6.3 F** No Brevo, criar o remetente `nao-responder@mecanify.com.br` e gerar uma **API key** e uma **SMTP key** (são diferentes).
- [ ] **6.4 F** No segredo `autotec-env` do OCI Vault, acrescentar `BREVO_API_KEY` e `BREVO_SENDER_EMAIL=nao-responder@mecanify.com.br`. As VMs pegam em cerca de 3 minutos.
- [ ] **6.5 F** Supabase → Authentication → SMTP: anotar o que está lá hoje e trocar para `smtp-relay.brevo.com`, porta `587`, login e SMTP key do Brevo, remetente `nao-responder@mecanify.com.br`, nome `Mecanify`.
- [ ] **6.6 F** Pedir recuperação de senha no app e enviar um convite de avaliação por e-mail em uma **oficina de teste**, para um endereço seu.
  *Pronto quando:* os dois chegam e aparecem nos registros do Brevo. Se o Brevo recusar por IP desconhecido, autorizar o IP das VMs no painel dele.

## Etapa 7 — Duas a três semanas depois

Uma vez por semana: olhar **Spam**, **Admin → Mail flow** e **Admin → Domains → Check health**, e a caixa antiga do Zoho.

- [ ] **7.1 F** Nenhuma falha de recebimento ou envio no período.
- [ ] **7.2 F** Exportar do Zoho o que chegou depois da virada, se houver, e importar.
- [ ] **7.3 F** Confirmar que nem o Supabase nem o Vault (`SMTP_HOST`, `SMTP_USER`) apontam para o Zoho.
- [ ] **7.4 C** Com autorização, tirar `include:zohomail.com` do SPF e apagar `zmail._domainkey` e `zoho-verification`.
- [ ] **7.5 F** Repetir o teste 5.2. Só então cancelar o Zoho.
- [ ] **7.6 F** Marcar no calendário uma exportação mensal (**Settings → Import / Export → Export as .mbox**, por caixa).

---

## Desfazer (voltar ao Zoho)

1. **F** Cloudflare → Email → Email Routing → desativar. Isso libera os registros MX.
2. **C**, com autorização, recria os MX: `mx.zoho.com` (10), `mx2.zoho.com` (20), `mx3.zoho.com` (50).
3. **C** confere que o SPF ainda tem `include:zohomail.com`.
4. **F** manda um teste para `contato@` e confere no Zoho.

Se só uma caixa falhar, não precisa desfazer tudo: criar em Email Routing uma regra do endereço direto para o Gmail.

## Comando de conferência (C)

```bash
for q in "MX mecanify.com.br" "TXT mecanify.com.br" "TXT _dmarc.mecanify.com.br" "TXT resend._domainkey.mecanify.com.br"; do
  set -- $q; echo "== $q"
  curl -s -H 'accept: application/dns-json' "https://cloudflare-dns.com/dns-query?type=$1&name=$2" | jq -r '.Answer[]?.data'
done
for u in https://app.mecanify.com.br/api/v1/health https://www.mecanify.com.br https://admin.mecanify.com.br https://mail.mecanify.com.br/api/health; do
  curl -s -o /dev/null -w "%{http_code} $u\n" "$u"
done
```

Depois da virada: MX só com `*.mx.cloudflare.net`; um TXT `v=spf1`; `_dmarc` com `v=DMARC1; p=none`; DKIM do Resend presente após o passo 4.6.
