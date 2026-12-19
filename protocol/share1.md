# Interface para outros apps (Share1)

Contrato estável para outros apps do usuário mandarem algo ao celular pareado. Só muda de forma compatível; uma mudança incompatível sai como `Share2`, ao lado.

- Barramento de sessão, nome `io.github.shovelcheco2.Duplex.Service` (ativado sob demanda).
- Objeto `/io/github/shovelcheco2/Duplex/Share`, interface `io.github.shovelcheco2.Duplex.Share1`.
- Fonte da verdade: o XML em `desktop/duplex_service/share.py`.

| Membro | Assinatura | O que faz |
|---|---|---|
| `Version` (propriedade) | `u` | `1`. |
| `Capabilities` (propriedade) | `as` | `send-files`, `send-text`, `send-link`. |
| `ListDevices()` | `→ a(ssb)` | `(id, nome, conectado)` de cada aparelho pareado. |
| `SendFiles(as uris, s device, a{sv} opções)` | `→ as` | Oferece os arquivos e devolve um `transfer_id` por arquivo, na ordem. Opções desconhecidas são ignoradas. |
| `SendText(s texto, s device)` | `→ ()` | Envia texto. |
| `SendLink(s url, s device)` | `→ ()` | Envia um link. |
| `TransferChanged` (sinal) | `(s id, s estado, t enviados, t total)` | `offered`, `accepted`, `rejected`, `progress`, `done`, `failed`, `cancelled`. Só transferências do computador para o celular. |

Erros `io.github.shovelcheco2.Duplex.Error.*`:

- `InvalidArgument`: lista vazia, URI que não é `file://` local, pasta ou arquivo ilegível; texto vazio ou com mais de 16 000 caracteres; URL que não é `http`/`https` ou com mais de 2048 caracteres.
- `NotFound`: arquivo inexistente. Se um arquivo da lista for inválido, nenhum é oferecido.
- `NoDevice`: nenhum aparelho pareado, ou `device` desconhecido.
- `AmbiguousDevice`: `device` vazio com mais de um aparelho pareado.
- `NotConnected`: o aparelho está pareado mas fora da rede. Nada fica na fila.

## Regras

- `device` vazio é o único aparelho pareado.
- A chamada volta logo: o SHA-256 dos arquivos é calculado depois da resposta, e uma falha nessa hora chega como `failed` no sinal. Use timeout de até 5 s.
- Nada passa sem o aceite no celular, salvo o aceite automático que o próprio usuário ligou. Quem chama não vê token, credencial nem caminho de destino.
- Um arquivo oferecido e não aceito expira como `failed`.
