# 0001 — Backend próprio, sem reaproveitar KDE Connect/GSConnect

Data: 2026-12-18 · Estado: proposta, aguardando validação

## Contexto

O Duplex precisa de pareamento, mensagens e transferência entre um Android e um desktop GNOME/Wayland. Havia duas opções:

1. **Interface própria sobre um backend existente**: GSConnect (extensão do GNOME Shell, GPL-2.0) falando o protocolo do KDE Connect, com o app KDE Connect no Android.
2. **Backend próprio**: serviço Python no desktop e app Kotlin, com protocolo pequeno e versionado.

## Avaliação

| | Reaproveitar GSConnect/KDE Connect | Backend próprio |
|---|---|---|
| Funções prontas | muitas (arquivos, clipboard, notificações, SMS, mídia) | só o que for feito |
| Onde roda no desktop | dentro do processo do GNOME Shell: uma falha afeta o Shell, e ele quebra a cada versão nova do GNOME | serviço separado, por usuário |
| API para outra interface | D-Bus do GSConnect, interno e sem garantia de estabilidade | contrato nosso (`protocol/v1.md`) |
| Android | o app é o KDE Connect, com interface e permissões dele; seria preciso fazer fork | app próprio em Compose |
| Modelo de confiança | TLS com certificados autoassinados trocados na primeira conexão (TOFU) e confirmação visual | pin do certificado pelo QR mais segredo de uso único, verificado antes de enviar qualquer dado |
| Licença | GPL: um fork herdaria a GPL | MIT, sem código de terceiros |
| Custo | baixo para começar, alto para personalizar | alto para chegar ao E1 |

O GSConnect não está instalado nesta máquina, então os fluxos dele não foram testados aqui. A avaliação acima se baseia na documentação e no código público do projeto.

## Decisão

Seguir com o backend próprio, como propõe o plano. Os motivos:

- o objetivo é uma experiência própria nos dois lados, o que exigiria fork do app Android de qualquer jeito;
- um serviço fora do Shell sobrevive às atualizações do GNOME;
- o pareamento por QR com pin dá uma garantia mais forte que TOFU, sem precisar comparar códigos na tela.

O E0 mostrou que o caminho próprio é viável: pareamento, pin e ping funcionam entre o serviço Python e o cliente Kotlin (ver README, "Como validar").

## Consequências

- Não há compatibilidade com KDE Connect. Quem usa os dois mantém os dois.
- Cada função nova (clipboard, notificações etc.) é trabalho nosso. O escopo do MVP precisa ficar pequeno.
- A decisão pode ser revista antes do E1 se você preferir acabamento a protocolo próprio.
