# PLANO DE TRABALHO 2: SISTEMA INSTALÁVEL, COM USUÁRIOS E HISTÓRICO

| Identificação | Dado |
|---|---|
| Código do documento | SDRAIR-A-00-00-00-01A-040A-D |
| Edição / data | 001 / 2026-12-25 |
| Situação | Aprovado. PT-09 a PT-16, PT-18 e PT-19 concluídos. Falta o PT-17: veja `docs/pendencias.md`. |
| Base | `docs/plan.md`, PT-00 a PT-08 concluídos |

Convenções: iguais às de `docs/plan.md`. **AVISO** é risco para pessoas, **CUIDADO** é risco para dados ou serviço, **NOTA** é apoio.

---

## 1. Descrição

### 1.1 Requisitos

| Nº | Pedido | Pacote |
|---|---|---|
| R8 | Instalar em outros computadores, como o Raspberry Pi. | PT-16 |
| R9 | Entrar com usuário e senha. Cadastrar o admin no primeiro acesso. | PT-10 |
| R10 | Ter níveis de acesso: admin, pesquisa e visualização. | PT-10 |
| R11 | Ter um painel Admin com gravação contínua e exclusão após um número de dias. | PT-11, PT-14 |
| R12 | Marcar dados para que não sejam excluídos. | PT-11, PT-13 |
| R13 | Pesquisar aviões que já passaram e voltar àquele momento no mapa. | PT-12, PT-13 |
| R14 | Exportar os dados. | PT-12, PT-13 |
| R15 | Gerar um mapa do trajeto captado, para análise. | PT-13 |
| R16 | Mostrar em um painel os problemas do receptor. | PT-15 |
| R17 | Identificar melhor os helicópteros e usar um ícone próprio. | PT-18 |
| R18 | Identificar aeronaves da polícia e de segurança pública. | PT-18 |
| R19 | Avisar quando uma aeronave escolhida, ou um helicóptero, for captada. | PT-19 |

### 1.2 Limites

- **Plano de voo:** o avião não transmite o plano de voo por ADS-B. O sistema exporta o **trajeto realmente captado** e a **rota provável** (origem e destino), estimada pelo indicativo. A rota provável pode estar errada e é identificada como estimativa.
- **Alcance:** o trajeto tem falhas onde a antena não recebeu sinal. O mapa mostra essas falhas com linha tracejada, sem inventar posição.
- **Sistemas:** o instalador atende a Linux da família Debian. Windows, macOS e celulares usam o radar pelo navegador.

### 1.3 Níveis de acesso

| Ação | Visualização | Pesquisa | Admin |
|---|---|---|---|
| Ver o radar ao vivo e a ficha das aeronaves | Sim | Sim | Sim |
| Ver se o receptor está funcionando | Sim | Sim | Sim |
| Pesquisar, reproduzir e gerar mapas | Não | Sim | Sim |
| Exportar | Não | Sim | Sim |
| Marcar "não excluir" e desfazer a própria marca | Não | Sim | Sim |
| Criar alertas para si | Não | Sim | Sim |
| Desfazer a marca de outra pessoa | Não | Não | Sim |
| Gravar, parar, excluir e definir o prazo | Não | Não | Sim |
| Ver detalhes das falhas e reiniciar o receptor | Não | Não | Sim |
| Cadastrar pessoas e trocar níveis | Não | Não | Sim |

NOTA: Esta tabela substitui a regra atual, em que qualquer aparelho da rede pode excluir e só o computador do radar pode gravar. O nível da pessoa passa a valer em qualquer aparelho, inclusive pelo Tailscale.

### 1.4 Decisões técnicas

| Decisão | Motivo |
|---|---|
| Distribuir um pacote `.deb` único. | Instala, atualiza e remove com `apt`, com as dependências. |
| Executar como serviço do `systemd`, com usuário próprio e sem privilégios. | Inicia com o computador e reinicia após falha. |
| Usar os pacotes `readsb`, `rtl-sdr` e `python3-aiohttp` do sistema. | Recebem correções de segurança pelo próprio sistema. |
| Guardar usuários em um SQLite separado das gravações. | Excluir ou copiar gravações não afeta as contas. |
| Proteger senhas com `scrypt`, da biblioteca padrão. | Não acrescenta dependência. |
| Manter o formato compacto das gravações. | Já está testado e usa cerca de 0,5 KB por aeronave-hora em simulação. |
| Criar um índice de passagens. | A pesquisa não precisa abrir os blocos comprimidos. |

---

## 2. Verificações já feitas

Consultas de 2026-12-25 ao arquivo oficial do Debian e ao PyPI.

| Item | Debian 13, base do Raspberry Pi OS atual | Situação |
|---|---|---|
| Python | 3.13 | Atende. O código exige 3.12 ou mais novo. |
| `rtl-sdr` | 2.0.2, para `arm64` e `armhf` | Mesma versão que já reconhece o V4 neste PC. |
| `readsb` | 3.14.1630, para `arm64` e `armhf` | Mais antigo que o deste PC (3.16). **Testar.** |
| `python3-aiohttp` | 3.11.16 | Mais antigo que o usado aqui (3.14). **Testar.** |

- **Debian 12 não atende:** tem Python 3.11 e `rtl-sdr` 0.6.0, anterior ao V4. Exija a versão 13.
- **Espaço estimado**, a partir da medição em simulação:

| Média de aeronaves no ar, 24 h por dia | Por dia | Por ano |
|---|---|---|
| 20 | 0,2 MB | 0,1 GB |
| 50 | 0,6 MB | 0,2 GB |
| 150 | 1,7 MB | 0,6 GB |

NOTA: Dados reais podem ocupar mais que a simulação, e o índice de passagens acrescenta espaço. Meça no PT-17.

---

## 3. Projeto

### 3.1 Primeiro acesso e login

1. No primeiro acesso, a página mostra somente o cadastro do admin.
2. No próprio computador, o cadastro abre direto. Em outro aparelho, a página pede um **código de instalação**, que o instalador mostra e que `sudo sdr-airplane codigo` repete.
3. Depois do cadastro, o código perde a validade e toda página exige login.
4. O admin cria as demais contas com uma senha provisória. A pessoa troca a senha ao entrar.

**CUIDADO: SEM O CÓDIGO, A PRIMEIRA PESSOA DA REDE A ABRIR A PÁGINA VIRARIA ADMIN.**

Proteções:

- Negue todas as rotas por padrão. Libere cada rota para um nível.
- Use cookie de sessão `HttpOnly` e `SameSite=Strict`. Guarde somente o resumo do código da sessão.
- Limite as tentativas erradas por conta e por endereço.
- Encerre as sessões e o fluxo ao vivo ao trocar a senha, mudar o nível ou desativar a conta.
- Impeça a remoção do último admin.
- Mantenha o filtro de rede, a verificação do `Host` e o cabeçalho `X-Radar`.
- Recupere a senha somente no computador: `sudo sdr-airplane senha NOME`.
- Guarde somente nome de usuário, nível e registro de ações. Não peça e-mail nem documento.

**CUIDADO: NA REDE LOCAL, A PÁGINA USA HTTP. A SENHA PASSA SEM CRIPTOGRAFIA. O TAILSCALE CRIPTOGRAFA A CONEXÃO. NÃO REPITA UMA SENHA USADA EM OUTRO LUGAR.**

### 3.2 Gravação, prazo e proteção

Opções do painel Admin:

| Opção | Valores | Padrão |
|---|---|---|
| Gravação | Sempre gravar / manual | Manual |
| Guardar os dados | Para sempre / excluir após N dias | Para sempre |
| Espaço livre mínimo | Tamanho em GB | 1 GB |

- **Passagem:** período em que uma aeronave foi recebida. Termina após 30 min sem sinal ou com a troca do indicativo.
- **Índice:** guarda, para cada passagem, código ICAO, matrícula, modelo, indicativo, início, fim, altitudes e área percorrida.
- **Não excluir:** protege o trajeto da aeronave. Uma segunda opção protege todo o espaço aéreo daquele período.
- **Limpeza:** roda uma vez por dia. Antes de apagar um bloco, copia as passagens protegidas para um bloco próprio.
- **Mudança de prazo:** ao diminuir o prazo, mostre quantas passagens e dias serão apagados. Exija confirmação.
- **Disco cheio:** pare de gravar e avise. Nunca apague dados fora do prazo para liberar espaço.
- **Gravações atuais:** entram no índice na atualização. Faça uma cópia do banco antes.

**CUIDADO: A EXCLUSÃO NÃO PODE SER DESFEITA.**

**CUIDADO: O RASPBERRY PI PODE LIGAR COM A HORA ERRADA. NÃO GRAVE NEM APAGUE ANTES DE A HORA SER SINCRONIZADA.** Sem internet, o admin pode confirmar a hora manualmente.

### 3.3 Pesquisa, mapa e exportação

1. Pesquise por matrícula, indicativo, código ICAO, modelo, período, altitude ou área visível no mapa.
2. Cada resultado mostra horário, duração, altitudes e situação (protegido ou data de exclusão).
3. **Voltar a este momento** abre a reprodução naquele instante, com a aeronave selecionada e todo o tráfego ao redor.
4. **Ver trajeto** mostra o caminho completo, colorido pela altitude, e um gráfico de altitude e velocidade. Permite comparar até 10 passagens.
5. **Exportar** gera os arquivos abaixo.

| Formato | Uso |
|---|---|
| CSV | Planilha. Um ponto por linha. |
| GeoJSON | Programas de mapa, como o QGIS. |
| KML | Google Earth, com altitude. |
| PNG | Imagem do mapa, com dados do voo e crédito do OpenStreetMap. |

Todo arquivo traz os horários em UTC, a origem dos dados, a precisão (até 60 m de desvio) e a indicação de rota estimada.

NOTA: A imagem usa somente os mapas da área mostrada. Não baixe mapas em massa: a política do OpenStreetMap proíbe.

### 3.4 Painel do receptor

Um indicador no topo mostra **Tudo certo**, **Atenção** ou **Falha**. Ao clicar, abre um painel pequeno com cada item, a causa provável e a ação.

| Item | O que detecta |
|---|---|
| Receptor USB | Ausente, ocupado, sem permissão ou com reconexões frequentes |
| Decodificador | `readsb` ausente ou reiniciando, com a última mensagem de erro |
| Sinal | Mensagens por minuto, aeronaves com posição, ruído, sinal forte demais e amostras perdidas |
| Computador | Pouco disco, temperatura alta e, no Raspberry Pi, energia insuficiente |
| Relógio | Hora não sincronizada |
| Gravação | Parada, atrasada ou com erro de disco |
| Internet e bases | Mapa ou consultas indisponíveis. Não afeta a recepção. |

- Mostre as falhas dos últimos 7 dias, com início, duração e quantidade.
- Permita ao admin reiniciar o receptor e baixar um relatório de diagnóstico, sem senhas nem posição.

NOTA: O sistema não distingue com certeza uma antena solta de um céu sem aviões. Nesse caso, mostre "sem sinal" e as duas hipóteses.

### 3.5 Helicópteros e segurança pública

Identifique o helicóptero por três fontes, nesta ordem:

1. Classe da aeronave no registro da ANAC (códigos que começam com `H`).
2. Modelo ICAO, em uma lista de modelos de helicóptero.
3. Categoria transmitida pela própria aeronave (`A7`).

Verificação de 2026-12-25, com o registro da ANAC e a base local:

| Aeronaves ativas na ANAC | Total | Com código ICAO na base local |
|---|---|---|
| Helicópteros | 2.592 | 777 (30%) |
| Segurança pública | 304 | 86 (28%) |
| Helicópteros de segurança pública | 188 | 43 (23%) |

Para as demais, procure a matrícula no indicativo transmitido, que pode ser a própria matrícula. Permita também que o admin associe um código ICAO a uma matrícula e corrija a classificação.

- Mostre o helicóptero com ícone próprio, com rotor, no mapa e na lista.
- Marque como **segurança pública** a aeronave cujo operador, no registro da ANAC, seja polícia, bombeiros ou secretaria de segurança. Separe polícia de bombeiros.
- Guarde somente a classificação e o nome do órgão público. Não importe nomes de pessoas físicas.
- Mostre a fonte da classificação na ficha. Sem fonte, não suponha.
- Acrescente os filtros **Helicópteros** e **Segurança pública** na lista e na pesquisa.

NOTA: Aeronaves da polícia podem voar sem transmitir ADS-B ou sem enviar a posição. A ausência no mapa não indica que elas não estão por perto.

### 3.6 Alertas

| Alerta | Condição |
|---|---|
| Aeronave específica | Matrícula, indicativo ou código ICAO escolhido |
| Helicópteros | Qualquer helicóptero captado |
| Segurança pública | Qualquer aeronave dessa classificação |

- **Aviso:** um cartão na página com matrícula, modelo, altitude, velocidade e direção. O clique mostra a aeronave no mapa.
- **Voz e som:** opcionais. Exemplo: "Helicóptero PR-ABC por perto, a 1.500 pés".
- **Distância:** opcional, como "avisar somente a menos de 20 km". Exige informar a posição da antena, que fica guardada só no computador do radar. Sem ela, o aviso significa "captada pelo receptor".
- **Repetição:** um aviso por passagem.
- **Histórico:** os avisos ficam guardados, mesmo com a página fechada, e levam ao momento na reprodução, se houver gravação.

NOTA: O som e a voz exigem a página aberta. O navegador só os libera depois de um clique. Receber avisos no celular com a página fechada exige um serviço externo (D9).

### 3.7 Instalação

```bash
sudo apt install ./sdr-airplane_2.0.0_all.deb
```

| Conteúdo | Local |
|---|---|
| Programa | `/usr/lib/sdr-airplane` |
| Configuração | `/etc/sdr-airplane/config.toml` |
| Gravações, usuários e mapas | `/var/lib/sdr-airplane` |

- O instalador inicia o serviço e mostra o endereço e o código de instalação.
- O serviço `readsb` do sistema não pode rodar ao mesmo tempo. Se ele já estiver em uso, avise antes de pará-lo.
- Atualizar mantém os dados. Remover também mantém os dados. Só `apt purge` os apaga.
- `./run.sh` continua disponível para desenvolvimento.

---

## 4. Procedimento de execução

### 4.1 Sequência e agentes

A integração (coordenador) une os trabalhos, revisa e faz os commits. Cada agente altera só os seus arquivos. O agente de testes trabalha nas rodadas 1 e 2 e é o único que altera `tests/`.

**Rodada 0, sem paralelo**

| Agente | Trabalho |
|---|---|
| Coordenador (Claude) | PT-09: contratos, divisão do `server.py` e da página em módulos, prova no Debian 13. Evita que dois agentes alterem o mesmo arquivo. |

**Rodada 1, seis agentes em paralelo: base do sistema**

| Agente | Quem | Trabalho | Pacote |
|---|---|---|---|
| 1. Acesso | Claude | Login, primeiro admin, níveis e sessões, com as telas de entrada | PT-10 |
| 2. Gravação | Claude | Gravação contínua, prazo, "não excluir" e limpeza | PT-11 |
| 3. Histórico | Codex | Índice de passagens e pesquisa | PT-12 |
| 4. Exportação | Codex | Arquivos CSV, GeoJSON e KML | PT-12 |
| 5. Identificação | Codex | Helicópteros, segurança pública e ícones | PT-18 |
| 6. Testes | Claude | Testes de todos os pacotes da rodada | Todos |

**Rodada 2, seis agentes em paralelo: telas e instalação**

| Agente | Quem | Trabalho | Pacote |
|---|---|---|---|
| 1. Pesquisa e mapas | Claude | Pesquisa, voltar ao momento, trajeto, comparação e imagem | PT-13 |
| 2. Painel Admin | Claude | Pessoas, gravação, prazo e espaço | PT-14 |
| 3. Painel do receptor | Codex | Coleta das falhas e painel | PT-15 |
| 4. Alertas | Claude | Regras, cartão, voz e histórico | PT-19 |
| 5. Instalador | Codex | Pacote `.deb`, serviço, atualização e remoção | PT-16 |
| 6. Testes | Claude | Testes de todos os pacotes da rodada | Todos |

NOTA: O Codex fica com cinco trabalhos: histórico, exportação, identificação, painel do receptor e instalador. O ambiente dele bloqueia a rede; o coordenador executa os testes que dependem dela e revisa todo o código antes do commit.

**Rodada 3, sem paralelo**

| Quem | Trabalho |
|---|---|
| Coordenador e usuário | PT-17: revisão de segurança, teste no Raspberry Pi e com o receptor real |

### 4.2 Pacotes

| Pacote | Trabalho | Aceitação |
|---|---|---|
| **PT-09** | Definir os contratos. Rodar a suíte atual no Debian 13 com os pacotes do sistema. | A suíte passa. Se não passar, o pacote leva o `aiohttp` junto, um arquivo por tipo de processador. |
| **PT-10** | Contas, sessões, níveis e primeiro acesso. | Toda rota é testada com cada nível e sem login. Sem o código, outro aparelho não cria o admin. |
| **PT-11** | Gravação contínua, prazo, proteção e limpeza. | Dado protegido sobrevive à limpeza e a uma queda no meio dela. Com a hora errada, nada é apagado. |
| **PT-12** | Índice, pesquisa e arquivos de exportação. | Pesquisa em até 1 s com 1 milhão de passagens neste PC. Os arquivos abrem no QGIS, no Google Earth e em planilha. |
| **PT-13** | Telas de pesquisa, trajeto, comparação e imagem. | Da pesquisa ao momento no mapa em até 3 cliques, no PC e no celular. |
| **PT-14** | Tela Admin: pessoas, gravação, prazo e espaço. | A redução do prazo mostra o que será apagado. |
| **PT-15** | Coleta das falhas e painel do receptor. | Cada falha simulada mostra causa e ação corretas. |
| **PT-16** | Pacote, serviço, atualização e remoção. | Instala, atualiza e remove em um Debian 13 limpo, sem perder dados. |
| **PT-17** | Teste no Raspberry Pi com o receptor real. | 24 h sem falha. Volta sozinho após queda de energia e após retirar o receptor. |

### 4.3 Entregas

1. **Fim da rodada 1:** login, níveis de acesso, gravação contínua e ícones de helicóptero.
2. **Fim da rodada 2:** pesquisa, mapas, painéis, alertas e instalador.
3. **Fim da rodada 3:** sistema aprovado no Raspberry Pi.

| **PT-18** | Classificação, ícone e filtros. | Os helicópteros ativos do registro da ANAC com código ICAO conhecido são reconhecidos. Nenhum nome de pessoa física é guardado. |
| **PT-19** | Alertas por aeronave, helicóptero e segurança pública. | Um aviso por passagem, em até 5 s após a primeira recepção da aeronave identificada. |

---

## 5. Decisões do usuário

| Nº | Decisão | Padrão se não houver resposta |
|---|---|---|
| D5 | Qual é o modelo do Raspberry Pi e a versão do sistema? | Pi 3, 4 ou 5, com Raspberry Pi OS de 64 bits baseado no Debian 13 |
| D6 | O que "não excluir" protege? | Só o trajeto da aeronave, com opção de proteger todo o espaço aéreo daquele período |
| D7 | Quem tem acesso de visualização pode ver gravações? | Não. Somente o radar ao vivo. |
| D8 | O radar terá um só receptor por instalação? | Sim. Cada computador funciona sozinho, sem juntar dados de vários. |
| D9 | Receber alertas no celular com a página fechada, por um serviço externo? | Não. Avisos somente na página. |

---

## 6. Requisitos de conclusão

1. Confirme a aceitação de todos os pacotes.
2. Confirme que o git e o pacote `.deb` não contêm senhas, gravações, mapas ou a posição do receptor.
3. Atualize o `README.md` com instalação, níveis de acesso e recuperação de senha.
4. Faça o commit final.

## 7. Referências

- [Raspberry Pi OS baseado no Debian 13](https://www.raspberrypi.com/news/trixie-the-new-version-of-raspberry-pi-os/)
- [Novidades do Debian 13](https://www.debian.org/releases/trixie/release-notes/whats-new.en.html)
- [Pacote `rtl-sdr` no Debian](https://tracker.debian.org/pkg/rtl-sdr)
- [Pacote `readsb` no Debian](https://packages.debian.org/trixie/readsb)
- [Registro Aeronáutico Brasileiro, ANAC](https://sistemas.anac.gov.br/dadosabertos/Aeronaves/RAB/)
- [Campos do `readsb`](https://raw.githubusercontent.com/wiedehopf/readsb/dev/README-json.md)
- [Política de uso das imagens do OpenStreetMap](https://operations.osmfoundation.org/policies/tiles/)
