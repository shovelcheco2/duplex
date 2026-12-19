# Segurança e modelo de ameaças

## O que se protege

- A chave privada TLS do desktop: `~/.local/share/duplex/identity/key.pem`, com modo 600 e diretório com modo 700.
- As credenciais dos dispositivos. O desktop guarda só o SHA-256 do token em `devices.db`, com modo 600. O Android guarda o token cifrado com AES-GCM, usando uma chave do Android Keystore que não pode ser exportada, e o exclui de backup.
- O conteúdo trocado: textos, links e arquivos. Só passa pela conexão TLS autenticada e não vai para o log.

## Quem se considera adversário

| Adversário | Mitigação | Teste |
|---|---|---|
| Alguém na mesma rede que vê ou altera o tráfego (MITM, ARP spoofing, AP falso) | TLS com o pin do certificado vindo do QR; sem trust-all e sem confiar na rede | `InteropTest`: um pin errado falha no handshake e a janela continua aberta (o segredo não foi enviado); `test_server.py` cobre pin errado no cliente de referência |
| Alguém na rede tentando parear sem ver o QR | segredo de 32 bytes; janela de 120 s, de uso único, que fecha após 5 erros; aceite manual no desktop | `test_pairing.py`, `test_server.py` |
| Alguém que fotografou um QR antigo | uso único e expiração; o segredo não serve de credencial | `test_window_expires`, `InteropTest` (reuso) |
| Dispositivo perdido ou despareado | `revoke` apaga a credencial: novas conexões recebem 401 e sessões abertas fecham com 4401 | `test_server.py` |
| Cliente que manda lixo ou mensagens grandes | schema fechado por tipo, limite de 64 KiB por mensagem e de 4 KiB no pareamento, binário recusado | `fixtures/messages.json` nos dois lados |
| Outro usuário da mesma máquina | arquivos com modo 600 e 700 | `test_identity_is_private_and_stable` |

Fora do escopo: root ou malware na própria máquina ou no próprio celular, e acesso físico ao celular desbloqueado.

## Decisões

- Nenhuma criptografia própria: TLS do OpenSSL (Python `ssl`) e do Conscrypt/JSSE (OkHttp), chave ECDSA P-256 gerada pela biblioteca `cryptography`.
- O pin é o SHA-256 do certificado inteiro, não do SPKI. Trocar o certificado exige parear de novo, e isso é intencional (ver "Rotação").
- A verificação de hostname é trocada pela verificação do pin na mesma sessão, porque o certificado não tem como conhecer o IP da rede local. O resto da validação TLS (assinatura do handshake e validade do certificado) continua ativo.
- O token vai no cabeçalho `Authorization`, nunca na URL. Os logs registram nome do dispositivo e IP, nunca tokens, segredos ou conteúdo. O terminal mostra o código de pareamento porque ele serve justamente para ser escaneado.
- Comparações de segredo e de token usam tempo constante (`hmac.compare_digest`).

## Rotação e re-pareamento

O certificado vale 20 anos. Para trocá-lo, apague `~/.local/share/duplex/identity/` e reinicie o serviço. Todos os celulares passam a falhar no pin e precisam parear de novo. Uma rotação sem re-pareamento (o certificado antigo assinando o novo) fica para quando houver motivo.

## Recebimento de arquivos

- Por padrão, arquivos de um aparelho já pareado são gravados sem pedir aceite, como entre aparelhos da mesma conta. A opção fica nas Preferências e no app. Aparelhos não pareados nem conseguem abrir a sessão.
- O nome vindo do outro aparelho é metadado não confiável. O protocolo recusa separadores, `..`, caracteres de controle e de formatação, e mais de 255 bytes. O desktop ainda tira pontos e espaços do começo e grava pelo descritor da pasta (`openat`), com `O_NOFOLLOW`, sem seguir links simbólicos.
- O arquivo vai para um `.part` com modo 600 e só ganha o nome final depois de conferir tamanho e SHA-256. O nome final é reservado com `O_EXCL`, então um arquivo existente nunca é substituído.
- Antes de aceitar, o desktop confere o espaço livre e o limite de tamanho (16 GiB). Disco cheio no meio apaga o `.part` e marca a transferência como falha.
- Só o aparelho envolvido acessa o conteúdo de uma transferência; para outro, a resposta é `404`.
- Arquivos recebidos nunca são abertos automaticamente. Links só abrem com um clique, e só `http` e `https` passam pela validação.

## Área de transferência

- A extensão do GNOME Shell manda ao celular o texto copiado no computador. Ela ignora conteúdo com o marcador de senha dos gerenciadores de senha, listas de arquivos e textos acima de 16 000 caracteres, e não lê nada se o serviço estiver parado.
- O que chega por `clipboard.set` não entra no histórico nem no log.
- No Android, o texto só é lido da área de transferência quando o usuário toca em **Enviar copiado**.

## Limitações conhecidas

- Não há rate limit por IP. A defesa contra força bruta é a janela de pareamento, que é curta, de uso único e limitada a 5 erros. Fora dela, `/v1/pair` responde `pairing_closed` sem processar nada.
- O código de pareamento aparece no terminal quando se usa `duplex-service pair` e fica no histórico de rolagem. Ele expira em 2 minutos.
- O histórico no desktop guarda o texto dos textos e links recebidos e enviados, sem cifrar, no `devices.db` com modo 600. **Limpar histórico** apaga.
- O app Android guarda o arquivo recebido em Downloads pelo MediaStore. Outros apps com acesso a Downloads podem vê-lo.
