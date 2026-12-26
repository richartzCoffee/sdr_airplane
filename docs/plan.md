# PLANO DE TRABALHO: RECEPTOR ADS-B COM MAPA WEB

| Identificação | Dado |
|---|---|
| Código do documento | SDRAIR-A-00-00-00-00A-040A-D |
| Edição / data | 001 / 2026-12-25 |
| Situação | Emitido para aprovação |
| Aplicabilidade | RTL-SDR Blog V4 (USB 0bda:2838), Ubuntu 26.04, Python 3.14 |

> Este plano usa a estrutura e o estilo da norma **S1000D**, com frases curtas no imperativo, como na ASD-STE100. "ADS-1000" foi interpretado como S1000D. O documento não é um módulo de dados S1000D formal: não há XML nem validação contra a norma.

**Convenções**

- **AVISO**: risco para pessoas.
- **CUIDADO**: risco para o equipamento, os dados ou o serviço.
- **NOTA**: informação de apoio.

---

## 1. Descrição

### 1.1 Objetivo

O sistema recebe sinais ADS-B em 1090 MHz. O sistema mostra as aeronaves em um mapa, em uma página web local.

### 1.2 Requisitos

| Nº | Requisito |
|---|---|
| R1 | Encontrar o RTL-SDR sem o usuário informar porta ou número de série. |
| R2 | Receber e decodificar ADS-B. |
| R3 | Mostrar as aeronaves em um mapa OpenStreetMap. |
| R4 | Mostrar os dados de voo de cada aeronave. |
| R5 | Completar os dados com bases públicas. |
| R6 | Salvar no PC as imagens de mapa já obtidas e reutilizá-las. |
| R7 | Dividir o trabalho em pacotes paralelos. |

### 1.3 Arquitetura

```text
 Antena -> RTL-SDR V4 -> readsb -> aircraft.json (memória)
              ^            ^             |
              |            |             v
           detector --> supervisor   leitor de estado <-- enriquecimento
                                         |                 (SQLite + API)
                                         v
 Navegador (Leaflet) <-- eventos SSE -- servidor web (aiohttp)
        ^                                |
        +------ /tiles/{z}/{x}/{y}.png --+--> cache em disco --> OpenStreetMap
```

| Módulo | Arquivo | Função |
|---|---|---|
| Detector | `src/sdr_airplane/detector.py` | Localiza o RTL-SDR na USB. |
| Supervisor | `src/sdr_airplane/receiver.py` | Inicia, vigia e reinicia o `readsb`. |
| Estado | `src/sdr_airplane/state.py` | Lê e valida o `aircraft.json`. |
| Enriquecimento | `src/sdr_airplane/enrich/` | Importa e consulta as bases públicas. |
| Mapa | `src/sdr_airplane/tiles.py` | Obtém, salva e entrega as imagens do mapa. |
| Servidor | `src/sdr_airplane/server.py` | Entrega a página, a API e os eventos. |
| Interface | `web/` | Mostra o mapa, a lista e a ficha da aeronave. |

### 1.4 Decisões técnicas

| Decisão | Motivo |
|---|---|
| Usar o `readsb` como decodificador. | Funcionou com este receptor. Não é necessário escrever um demodulador. |
| Usar Python com `aiohttp`. | Um só processo atende página, API, eventos e cache. |
| Usar Leaflet 1.9.4, salvo no projeto. | A interface não depende de CDN. |
| Usar SSE para atualizar o mapa. | O fluxo é só do servidor para o navegador. A reconexão é automática. |
| Usar SQLite para as bases. | Não exige servidor de banco de dados. |

---

## 2. Verificações já feitas

Os testes foram feitos em 2026-12-25, neste PC, em uma área temporária. Nenhum pacote foi instalado no sistema.

| Item | Resultado |
|---|---|
| Receptor na USB | Encontrado: `RTLSDRBlog`, `Blog V4`, série `00000001`. |
| Acesso sem `sudo` | Aprovado. |
| Biblioteca `librtlsdr` 2.0.2 do Ubuntu | Reconhece o V4 e o sintonizador R828D. |
| Driver de TV do kernel | Ocupa o receptor. A biblioteca o solta no início e o devolve no fim. |
| Recepção ADS-B, 90 s | 184 mensagens úteis, 2 aeronaves com posição, 0 amostras perdidas. |
| Cruzamento com as bases | As 2 aeronaves foram identificadas, com matrícula e modelo. |
| Rota por indicativo | A API retornou uma rota para o indicativo consultado. |

NOTA: O receptor usa a USB. Ele não cria uma porta serial, como `/dev/ttyUSB0`. O "número de série" é um texto gravado no receptor.

---

## 3. Requisitos preliminares

### 3.1 Condições necessárias

- O receptor e a antena estão conectados.
- Nenhum outro programa usa o receptor.
- O PC tem acesso à internet para o mapa e as bases.

### 3.2 Software

| Item | Situação | Ação |
|---|---|---|
| Python 3.14, `venv` | Instalado | Nenhuma |
| `aiohttp` 3.14 | Disponível no PyPI | Instalar no `.venv` |
| `readsb` 3.16 | Disponível no Ubuntu | Instalar com `sudo` |
| `rtl-sdr` 2.0.2 | Disponível no Ubuntu | Instalar com `sudo` (diagnóstico) |

### 3.3 Segurança

**AVISO: NÃO USE ESTE SISTEMA PARA NAVEGAÇÃO, SEPARAÇÃO DE AERONAVES OU DECISÃO OPERACIONAL. OS DADOS PODEM ESTAR INCOMPLETOS OU ERRADOS.**

**AVISO: NÃO INSTALE ANTENA EXTERNA DURANTE TEMPESTADE OU PERTO DE REDE ELÉTRICA.**

**CUIDADO: O PACOTE `readsb` INICIA UM SERVIÇO AUTOMÁTICO. ESSE SERVIÇO OCUPA O RECEPTOR. DESATIVE O SERVIÇO APÓS A INSTALAÇÃO.**

**CUIDADO: A PÁGINA NÃO TEM SENHA. USE O SISTEMA SOMENTE EM REDE DE CONFIANÇA. EM REDE PÚBLICA, USE `host = "127.0.0.1"`.**

NOTA: Este plano descreve a primeira versão. O login e os níveis de acesso de `docs/plan-2.md` substituem esta regra.

NOTA: Por decisão do usuário (2026-12-25), os aparelhos da mesma rede e do Tailscale podem ver o radar. Eles também podem excluir gravações. Somente o computador do radar pode iniciar ou parar a gravação.

---

## 4. Procedimento de execução

### 4.1 Sequência

```text
Etapa 0        Etapa 1 (em paralelo)                Etapa 2       Etapa 3
PT-00 Base --> PT-01 Detector e supervisor --+
          +--> PT-02 Estado e simulador -----+
          +--> PT-03 Bases públicas ---------+--> PT-06 ------> PT-07
          +--> PT-04 Cache do mapa ----------+    Integração    Teste real
          +--> PT-05 Interface web ----------+
```

Regras do trabalho paralelo:

1. Conclua o PT-00 antes de iniciar a Etapa 1.
2. Designe um agente para cada pacote da Etapa 1.
3. Altere somente os arquivos do seu pacote.
4. Use dados simulados. Não espere outro pacote.
5. Não altere um contrato sem parar e avisar os outros pacotes.
6. Permita somente ao PT-01 e ao PT-07 o uso do receptor. Só um programa pode usá-lo por vez.

### 4.2 PT-00: Base e contratos

1. Peça ao usuário para executar:

   ```bash
   sudo apt install readsb rtl-sdr
   sudo systemctl disable --now readsb
   ```

2. Crie o `.venv`, o `pyproject.toml` e a estrutura de pastas.
3. Escreva os contratos da seção 5 em `src/sdr_airplane/models.py`.
4. Grave exemplos de `aircraft.json` em `tests/fixtures/`. Não inclua a posição do receptor.
5. Faça o commit.

**Aceitação:** os testes iniciam e os contratos podem ser importados.

### 4.3 PT-01: Detector e supervisor (R1, R2)

1. Leia `/sys/bus/usb/devices`. Procure o fabricante `0bda` com o produto `2838` ou `2832`.
2. Se houver mais de um receptor, dê preferência ao `Blog V4`.
3. Obtenha o índice do receptor escolhido na `librtlsdr`. Não dependa só da série: `00000001` pode se repetir.
4. Inicie o `readsb` com ganho de 49,6 dB (configurável) e saída JSON a cada 1 s. Não use o ganho `auto`: nos testes com o V4, ele não recebeu mensagens.
5. Grave o JSON em `$XDG_RUNTIME_DIR`, para não desgastar o disco.
6. Procure o receptor a cada 2 s quando ele estiver ausente.
7. Reinicie o `readsb` após falha. Aumente a espera de 1 s até 30 s.
8. Informe um destes estados: `procurando`, `iniciando`, `recebendo`, `sem_sinal`, `ocupado`, `erro`.
9. No fim, encerre somente o `readsb` que este sistema iniciou.

**Aceitação:** o receptor é encontrado sem configuração. Após ser retirado e recolocado, a recepção volta sem ação no programa.

### 4.4 PT-02: Estado e simulador (R2, R4)

1. Leia o `aircraft.json` a cada 1 s.
2. Aceite campos ausentes. Uma aeronave pode não ter posição, voo ou altitude.
3. Trate `alt_baro` igual a `"ground"` como aeronave no solo.
4. Mantenha o rastro recente de cada aeronave.
5. Marque a posição como antiga após 15 s. Remova a aeronave após 60 s sem mensagem.
6. Crie um simulador com o mesmo formato do `readsb`.

**Aceitação:** o sistema funciona com o simulador, sem receptor.

### 4.5 PT-03: Bases públicas (R5)

| Ordem | Base | Uso | Chave |
|---|---|---|---|
| 1 | tar1090-db (dados Mictronics) | Matrícula, tipo e modelo | Código ICAO |
| 2 | ANAC, Registro Aeronáutico Brasileiro | Fabricante, ano, assentos, validade do CVA | Matrícula |
| 3 | adsbdb (API) | Operador, foto quando houver e rota provável | Código ICAO e indicativo |

NOTA: O arquivo da ANAC não contém o código ICAO. Obtenha primeiro a matrícula na base 1. Depois remova o hífen: `PS-ZZA` torna-se `PSZZA`. No teste, 5.030 de 5.053 matrículas brasileiras tiveram par.

1. Baixe as bases 1 e 2 para `data/`. Importe os dados para o SQLite.
2. Faça a importação em uma transação. Se houver falha, mantenha a base anterior.
3. No arquivo da ANAC, ignore a linha 1. Ela contém a data. Use `;` como separador e UTF-8 com BOM.
4. Atualize as bases a cada 7 dias, em segundo plano.
5. Consulte a base local primeiro. Use a API somente para os dados que faltam.
6. Salve as respostas da API: 30 dias para aeronave, 24 h para rota, 24 h para "não encontrado".
7. Faça no máximo 1 consulta por segundo. Se receber o código 429, pare por 5 min.
8. Mostre a rota como **provável**. Ela vem do indicativo, não do sinal recebido.
9. Não importe os campos de proprietário e operador da ANAC. Eles podem conter dados pessoais.

**CUIDADO: NÃO FOI ENCONTRADA UMA LICENÇA DECLARADA NO REPOSITÓRIO tar1090-db. USE O ARQUIVO LOCALMENTE. NÃO O INCLUA NO GIT.**

**Aceitação:** E4F001 retorna PS-ZZA, Embraer, 2019, 143 assentos. Sem internet, a busca local continua a funcionar.

### 4.6 PT-04: Cache do mapa (R3, R6)

1. Entregue as imagens em `/tiles/{z}/{x}/{y}.png`.
2. Valide `z`, `x` e `y` antes de acessar o disco. Limite `z` a 19.
3. Se a imagem estiver no disco e for válida, entregue-a sem usar a internet.
4. Se não estiver, baixe-a de `https://tile.openstreetmap.org/{z}/{x}/{y}.png` e salve-a.
5. Salve também a validade e o `ETag`. Sem validade informada, use 7 dias.
6. Quando a imagem vencer, pergunte ao servidor se ela mudou (`If-None-Match`). Se não mudou, mantenha o arquivo.
7. Se a internet falhar, entregue a imagem vencida.
8. Una pedidos simultâneos da mesma imagem em um só download.
9. Limite o cache a 2 GB. Acima disso, remova as imagens usadas há mais tempo.
10. Deixe o endereço do mapa em arquivo de configuração.

**CUIDADO: NÃO CRIE DOWNLOAD ANTECIPADO DE REGIÕES. A POLÍTICA DO OPENSTREETMAP PROÍBE ESSA FUNÇÃO E PODE BLOQUEAR O ACESSO.**

NOTA: Envie um `User-Agent` próprio, com o nome do programa. Para aplicativos, a política trata o contato como opcional. Por decisão do usuário (D1), nenhum contato é enviado.

**Aceitação:** a segunda visita à mesma área não faz download. O teste usa um servidor falso, não o OpenStreetMap.

### 4.7 PT-05: Interface web (R3, R4)

1. Mostre o mapa em tela cheia, com `© OpenStreetMap contributors` sempre visível.
2. Mostre cada aeronave com um ícone girado conforme a proa. Use a cor para indicar a altitude.
3. Mostre o rastro da aeronave selecionada.
4. Mostre uma lista com busca e ordenação. Inclua as aeronaves sem posição.
5. Mostre a ficha: indicativo, matrícula, modelo, fabricante, ano, operador, rota provável, altitude, velocidade, proa, razão de subida, transponder e sinal.
6. Mostre altitude em pés e metros. Mostre velocidade em nós e km/h.
7. Destaque os códigos 7500, 7600 e 7700.
8. Mostre o estado do receptor e o tempo desde a última mensagem.
9. Centralize o mapa nas primeiras aeronaves recebidas. Salve a última vista no navegador.
10. Insira os dados externos como texto, nunca como HTML.

**Aceitação:** a página funciona com dados simulados, em tela de PC e de celular.

### 4.8 PT-06: Integração

1. Una os módulos em `server.py`.
2. Crie um único comando: `./run.sh`. Ele prepara o ambiente, inicia o sistema e abre o navegador.
3. Use a porta 8080. Se estiver ocupada, use a próxima porta livre.
4. Execute todos os testes com o simulador.
5. Escreva o `README.md`.

**Aceitação:** um comando inicia tudo. `Ctrl+C` encerra tudo e libera o receptor.

### 4.9 PT-07: Teste com o receptor real

1. Execute `./run.sh` sem configuração.
2. Confirme aeronaves no mapa e na ficha.
3. Retire e recoloque o receptor. Confirme o retorno da recepção.
4. Recarregue o mapa. Confirme o uso do cache.
5. Desligue a internet. Confirme que a recepção continua.
6. Compare uma aeronave com um site público de rastreamento.
7. Opere por 1 h. Confirme que não há falha nem aumento contínuo de memória.

### 4.10 PT-08: Gravação e reprodução

Incluído em 2026-12-25, a pedido do usuário. O contrato completo está em `docs/contracts.md`.

1. Grave em `data/recordings.sqlite` somente os pontos em que o voo muda. Refaça os demais por interpolação.
2. Inicie e pare a gravação na página, ou grave desde o início com `./run.sh --record`.
3. Reproduza com pausa, busca por instante e velocidade de 1x a 120x.
4. Mantenha a recepção e a gravação ativas durante a reprodução.

**Aceitação:** o erro de posição não passa de 60 m e o consumo não passa de 5 KB por aeronave-hora.

---

## 5. Contratos entre os pacotes

| Interface | Conteúdo |
|---|---|
| `GET /` | Página web |
| `GET /api/events` | SSE: eventos `aircraft` e `status`, a cada 1 s |
| `GET /api/aircraft/{hex}` | Ficha completa e rastro |
| `GET /api/status` | Estado do receptor, das bases e do cache |
| `GET /tiles/{z}/{x}/{y}.png` | Imagem do mapa |
| `GET`, `POST` e `DELETE /api/recordings` | Lista, início e exclusão de gravações |
| `GET /api/replay/{id}/events` | SSE da reprodução |

Exemplo do evento `aircraft` (valores ilustrativos):

```json
{
  "now": 1798200031.0,
  "aircraft": [{
    "hex": "e4f001", "flight": "AZU7305", "lat": -10.0, "lon": -40.0,
    "alt_ft": 8275, "on_ground": false, "speed_kt": 262.2, "track": 180.0,
    "vrate_fpm": -900, "squawk": null, "seen_s": 0.4, "seen_pos_s": 0.6,
    "stale": false, "rssi": -24.3,
    "registration": "PS-ZZA", "type": "E295"
  }]
}
```

Regras: use `null` para dado ausente. Use `hex` em minúsculas. Use UTC em segundos.

---

## 6. Localização de falhas

| Sintoma | Causa provável | Ação |
|---|---|---|
| Estado `procurando` | Receptor sem conexão | Troque a porta USB. Execute `lsusb`. |
| Estado `ocupado` | Outro programa usa o receptor | Verifique o serviço: `systemctl status readsb`. |
| Estado `sem_sinal` | Antena inadequada ou sem visada | Aproxime a antena da janela, na vertical. |
| Poucas aeronaves | Antena ajustada para outra faixa | Ajuste cada haste para cerca de 6,9 cm (¼ de onda). |
| Aeronave na lista, mas não no mapa | A posição não foi recebida | Aguarde. Algumas aeronaves não enviam posição. |
| Mapa cinza | Sem internet ou acesso bloqueado | Verifique a rede e o `User-Agent`. |

NOTA: O sinal recebido no teste foi fraco, com média de -25 dBFS. A posição da antena é a primeira melhoria a tentar.

---

## 7. Decisões do usuário

| Nº | Decisão | Padrão se não houver resposta |
|---|---|---|
| D1 | Enviar um contato ao OpenStreetMap? | **Decidido em 2026-12-25: não enviar.** O programa envia somente o próprio nome. |
| D2 | Permitir consultas à adsbdb? A API recebe o código e o indicativo das aeronaves vistas. | Ligado, com opção de desligar. |
| D3 | Informar a posição da antena, para calcular a distância? | Não informar. O mapa funciona sem ela. |
| D4 | Abrir a página para outros aparelhos da rede? | Não. Somente neste PC. |

---

## 8. Requisitos de conclusão

1. Confirme a aceitação de todos os pacotes.
2. Confirme que o git não contém bases, imagens de mapa, senhas ou a posição do receptor.
3. Confirme que o receptor está livre após o encerramento.
4. Faça o commit final.

## 9. Referências

- [Política de uso das imagens do OpenStreetMap](https://operations.osmfoundation.org/policies/tiles/)
- [Guia do RTL-SDR Blog V4](https://www.rtl-sdr.com/V4)
- [readsb](https://github.com/wiedehopf/readsb)
- [tar1090-db](https://github.com/wiedehopf/tar1090-db)
- [ANAC, dados do Registro Aeronáutico Brasileiro](https://sistemas.anac.gov.br/dadosabertos/Aeronaves/RAB/)
- [adsbdb](https://www.adsbdb.com)
- [S1000D](https://s1000d.org)
