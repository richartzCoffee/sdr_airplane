# sdr_airplane

Radar ADS-B local: recebe os sinais das aeronaves com um RTL-SDR e mostra tudo em um mapa no navegador.

> **Aviso:** não use para navegação, separação de aeronaves ou decisão operacional.

## O que é preciso

| Item | Detalhe |
|---|---|
| Receptor | RTL-SDR na USB. Testado com o RTL-SDR Blog V4. Sem receptor, use o modo simulado. |
| Antena | Para 1090 MHz, perto da janela ou em lugar aberto. Em um dipolo, cada haste com cerca de 6,9 cm. |
| Sistema | Linux da família Debian, como Debian 13, Ubuntu 26.04 ou Raspberry Pi OS de 64 bits baseado no Debian 13. |
| Programas | Python 3.12 ou mais novo, `readsb` e `rtl-sdr`. |
| Internet | Na instalação e para baixar os mapas e as bases públicas. Depois, o radar recebe aeronaves sem internet. |
| Navegador | Atual, no computador ou no celular. Testado no Chrome. |

## Começar rápido

```bash
sudo apt install git python3-venv readsb rtl-sdr
sudo systemctl disable --now readsb    # libera o receptor
git clone https://github.com/richartzCoffee/sdr_airplane.git
cd sdr_airplane
./run.sh                               # sem receptor: ./run.sh --simulate
```

O navegador abre em `http://127.0.0.1:8080/` e pede o cadastro do admin. Na primeira vez, o programa baixa as bases públicas, e a identificação das aeronaves pode demorar um pouco.

## Seus dados

Contas, gravações, alertas e mapas ficam somente no seu aparelho, na pasta `data/`, que o git ignora. Não publique essa pasta nem os arquivos exportados: as aeronaves captadas mostram a região da sua antena.

O programa consulta o OpenStreetMap (imagens do mapa que você abre), o GitHub e a ANAC (bases públicas) e a adsbdb (código e indicativo das aeronaves). Para desligar o mapa e a adsbdb, veja `config.example.toml`.

## Instalar como serviço

Funciona em Raspberry Pi 3, 4 ou 5 (64 bits) e em computadores com Debian 13 ou sistema mais novo da mesma família.

1. Gere o pacote neste repositório. O arquivo sai em `dist/`.

   ```bash
   packaging/build.sh
   ```

2. Copie o arquivo para o aparelho de destino e instale:

   ```bash
   sudo apt install ./sdr-airplane_0.1.0_all.deb
   ```

3. Abra o endereço que o instalador mostra e cadastre o admin com o **código do primeiro acesso**. Para ver o código de novo, use `sudo sdr-airplane codigo`.

O radar passa a ligar junto com o aparelho e volta sozinho depois de uma falha. Se o `readsb` já estiver em uso por outro sistema, o instalador não o desliga e mostra como trocar.

| Para | Comando |
|---|---|
| Ver o endereço e a situação | `sdr-airplane` |
| Trocar uma senha esquecida | `sudo sdr-airplane senha NOME` |
| Ver mensagens do serviço | `journalctl -u sdr-airplane` |
| Atualizar | instale o pacote novo do mesmo modo; os dados ficam |
| Remover e guardar os dados | `sudo apt remove sdr-airplane` |

> **Cuidado:** `sudo apt purge sdr-airplane` apaga também as contas, as gravações e a configuração.

## Usar sem instalar

Prepare o computador como em **Começar rápido**. Depois:

```bash
./run.sh              # encontra o RTL-SDR sozinho e abre o navegador
./run.sh --simulate   # aeronaves simuladas, sem o receptor
./run.sh codigo       # código do primeiro acesso
./run.sh senha NOME   # troca uma senha esquecida
./run.sh --help       # outras opções
```

`Ctrl+C` encerra tudo e libera o receptor.

## Pessoas e níveis

No primeiro acesso, a página pede o cadastro do admin. No próprio computador do radar, o código não é necessário. Depois, o admin cadastra as outras pessoas em **Admin > Pessoas**, com uma senha provisória que cada uma troca ao entrar.

| Ação | Visualização | Pesquisa | Admin |
|---|---|---|---|
| Ver o radar ao vivo e se o receptor funciona | Sim | Sim | Sim |
| Pesquisar, reproduzir, exportar, marcar "Não excluir" e criar alertas | Não | Sim | Sim |
| Gravar, excluir, definir prazo, cadastrar pessoas e reiniciar o receptor | Não | Não | Sim |

## Abrir em outros aparelhos

Celulares e computadores **na mesma rede** podem abrir o endereço "Na mesma rede" que aparece no terminal, como `http://192.168.0.10:8080/`. De fora de casa, use o endereço "Pelo Tailscale", com o Tailscale ligado nos dois aparelhos.

- **Senha na rede local:** a página usa HTTP, sem criptografia. O Tailscale criptografa. Não repita uma senha usada em outro lugar.
- **`tailscale serve` ou outro intermediário:** cadastre o admin antes de ligá-lo. O radar reconhece os intermediários comuns e ainda pede o código, mas um que não se identifique pareceria o próprio computador.
- **Só neste computador:** use `host = "127.0.0.1"` no `config.toml`.
- **Não abriu:** verifique se o aparelho está na rede principal. Redes de convidados costumam isolar os aparelhos.

## Mapa e configuração

O mapa funciona sem configuração. Para mudar porta, limites ou desligar o acesso ao OpenStreetMap, copie `config.example.toml` para `config.toml`, que fica fora do git. Na versão instalada, edite `/etc/sdr-airplane/config.toml` e use `sudo systemctl restart sdr-airplane`.

As imagens vistas ficam em `data/tiles/`, até 2 GB. Na versão instalada, os dados ficam em `/var/lib/sdr-airplane/`. Não há download antecipado de regiões, pois a política do OpenStreetMap o proíbe.

## Gravar, pesquisar e guardar

- **Gravar:** use o botão **Gravar** ou, em **Admin > Gravação**, a opção de gravar sempre.
- **Prazo:** o admin escolhe guardar para sempre ou excluir após alguns dias. Ao diminuir o prazo, o painel mostra o que será excluído e pede confirmação. A exclusão não pode ser desfeita.
- **Pesquisar:** encontra aeronaves que já passaram. **Voltar a este momento** mostra no mapa como estava; **Ver trajeto e baixar** gera imagem, planilha (CSV), KML ou GeoJSON.
- **Não excluir:** protege o trajeto, ou tudo o que voava em volta, da exclusão automática.
- **Disco quase cheio:** a gravação para e avisa. Nada fora do prazo é apagado.
- **Precisão:** só são guardados os pontos em que o voo muda; o resto é refeito por interpolação, com erro de até 60 m. Se o programa cair, perde-se cerca de 1 minuto.

A rota provável é estimada pelo indicativo. **Não é o plano de voo**, que o avião não transmite.

## Alertas e identificação

- **Alertas:** avisam sobre uma aeronave, qualquer helicóptero ou a segurança pública, com cartão, som e voz. Som e voz dependem de a página estar aberta. O histórico guarda os avisos por 90 dias.
- **Segurança pública:** a identificação usa o registro da ANAC. Essas aeronaves podem voar sem transmitir: a falta de aviso não indica que não há nenhuma por perto.
- **Correção:** o admin pode corrigir uma identificação na ficha da aeronave.

## Problemas no receptor

O botão **Receptor**, no topo, mostra se está tudo certo. Para o admin, ele abre a causa provável, o que fazer, as falhas dos últimos 7 dias, o reinício do receptor e um relatório sem senhas nem posições. O sistema não distingue uma antena solta de um céu sem aviões: nesse caso, ele mostra as duas hipóteses.

## Fontes de dados

- [tar1090-db](https://github.com/wiedehopf/tar1090-db) (Mictronics): matrícula e tipo.
- [ANAC, Registro Aeronáutico Brasileiro](https://sistemas.anac.gov.br/dadosabertos/Aeronaves/RAB/): fabricante, ano, assentos, CVA e órgãos públicos. Nomes de outros proprietários e operadores não são guardados.
- [adsbdb](https://www.adsbdb.com): operador, foto e rota provável. Recebe o código e o indicativo da aeronave consultada. Para desligar, use `adsbdb_enabled = false`.
- Fontes da página: [Chakra Petch](https://github.com/m4rc1e/Chakra-Petch) e Share Tech Mono, licença OFL.
- Mapa: © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).

## Desenvolver

```bash
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest -n auto
```

Os planos estão em [docs/plan.md](docs/plan.md) e [docs/plan-2.md](docs/plan-2.md). O que falta está em [docs/pendencias.md](docs/pendencias.md). Os contratos entre os módulos estão em [docs/contracts.md](docs/contracts.md) e [docs/contracts-2.md](docs/contracts-2.md).

`packaging/test.sh` confere o pacote em um Debian 13 limpo e precisa de Docker ou Podman.

## Licença

O código usa a [licença MIT](LICENSE). Os itens de terceiros mantêm as próprias licenças: Leaflet (`web/vendor/leaflet/LICENSE`), fontes da página (`web/vendor/fonts/`), mapas do OpenStreetMap e bases públicas.
