# Segurança e modelo de ameaças (E0)

## O que se protege

- A chave privada TLS do desktop: `~/.local/share/duplex/identity/key.pem`, com modo 600 e diretório com modo 700.
- As credenciais dos dispositivos. O desktop guarda só o SHA-256 do token em `devices.db`, com modo 600. O Android guarda o token cifrado com AES-GCM, usando uma chave do Android Keystore que não pode ser exportada, e o exclui de backup.
- No futuro, o conteúdo trocado (textos, links, arquivos). No E0 ainda não há troca de conteúdo.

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

## Limitações conhecidas no E0

- Não há rate limit por IP. A defesa de força bruta é a janela, que é curta, de uso único e limitada a 5 erros. Fora dela, `/v1/pair` responde `pairing_closed` sem processar nada.
- A revogação feita pela CLI é notada pela sessão aberta só na próxima mensagem. No E1, a revogação vai passar pelo IPC do serviço e fechar a sessão na hora.
- O aceite do pareamento é feito no terminal. A interface GTK entra no E1.
- O código no terminal fica no histórico de rolagem. Ele expira em 2 minutos, então o risco fica limitado.
