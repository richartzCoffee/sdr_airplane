# PENDÊNCIAS DO PLANO 2

| Identificação | Dado |
|---|---|
| Data | 2026-12-25 |
| Base | `docs/plan-2.md`. PT-09 a PT-16, PT-18 e PT-19 concluídos |
| Falta | PT-17: testes com aparelhos reais |

Situação na data: 1141 testes passaram no PC de desenvolvimento (Python 3.14) e 1081 no Debian 13, com 60 pulados porque a imagem de teste não tem `git` nem `node`. A versão nova já recebeu aeronaves com o RTL-SDR real no PC.

Marque cada item com `[x]` ao concluir e anote a data e o resultado.

## 1. Testes com aparelhos reais

### 1.1 Celular

- [ ] Abrir o endereço "Na mesma rede" que aparece no terminal e entrar com nome e senha.
- [ ] Conferir o botão **Menu**, o mapa, a ficha e a pesquisa.
- [ ] Repetir pelo endereço "Pelo Tailscale", fora da rede de casa.

Se aparecer a página antiga, abra em aba anônima ou limpe os dados do site. Até agora, o tamanho de celular só foi testado no Chrome do PC.

### 1.2 Receptor USB

- [ ] Com o radar aberto, tirar o RTL-SDR, esperar 10 s e colocar de volta.

**Esperado:** o botão **Receptor** mostra a falha, a recepção volta sozinha e a falha aparece no histórico do painel.

### 1.3 Alertas

- [ ] Criar um alerta e ligar som e voz. Conferir se são ouvidos.
- [ ] Usar **Voltar a este momento** em um aviso real, com a gravação ligada.

### 1.4 Raspberry Pi

Aparelho: Raspberry Pi 3, 4 ou 5, com Debian 13 de 64 bits.

- [ ] Gerar o pacote com `packaging/build.sh`, copiar e instalar, como no `README.md`.
- [ ] Cadastrar o admin de outro aparelho, com o código do primeiro acesso.
- [ ] Deixar 24 h ligado, com gravação contínua, sem falhas.
- [ ] Desligar da tomada e ligar: o radar deve voltar sozinho.
- [ ] Tirar e recolocar o receptor.
- [ ] Ligar sem internet: não deve gravar nem excluir por prazo até a hora ser confirmada.
- [ ] Conferir temperatura, energia e amostras perdidas no painel **Receptor**.
- [ ] Medir o tempo da pesquisa e o uso de memória.

**CUIDADO: O TESTE DE DESLIGAR DA TOMADA PODE DANIFICAR O CARTÃO DE MEMÓRIA. FAÇA-O ANTES DE TER DADOS IMPORTANTES.**

O instalador já foi testado em um contêiner Debian 13 com systemd, sem receptor: instalar, atualizar, voltar após queda, conviver com um `readsb` em uso e remover.

## 2. Limitações conhecidas

| Assunto | Situação | Possível melhoria |
|---|---|---|
| Pesquisa | Com 1 milhão de passagens, no PC, a maioria das buscas leva menos de 0,6 s. A pior combinação de filtros levou 1,9 s, acima da meta de 1 s. | Medir no Raspberry Pi e criar um índice para essa combinação. |
| Sem sinal | O sistema não distingue antena solta de céu sem aviões. | Nenhuma prevista: o painel mostra as duas hipóteses. |
| Alertas | A página só liga, desliga e exclui regras. | Tela para editar; a rota `PATCH /api/alerts/{id}` já aceita. |
| Alertas | Com duas abas abertas, as duas tocam. | Tocar só em uma. |
| Alertas | Não há aviso no celular com a página fechada. | Exigiria um serviço externo; decidir antes. |
| Alertas | O momento de um aviso só pode ser revisto depois de gravado em disco, até 1 minuto. | Nenhuma prevista. |
| Segurança pública | A pesquisa filtra um órgão por vez. | Opção "qualquer órgão" na API e na página. |
| Comparação | Trajetos quase iguais se sobrepõem no mapa e na imagem. | Afastar os números de início e fim. |
| Rede local | A página usa HTTP, sem criptografia. O Tailscale criptografa. | HTTPS na rede local. |
| Hora que volta | Os pontos do rastro ao vivo guardados antes do acerto ficam com a hora antiga até a aeronave sair. | Ajustar em `state.py`, como já é feito com as aeronaves. |

## 3. Ainda sem teste

- Navegadores além do Chrome, e leitor de tela.
- KML e GeoJSON abertos no Google Earth e no QGIS. O conteúdo é conferido só pelos testes automáticos.
- Ruído alto e gravação atrasada no painel **Receptor**: não há teste automático.
- Gravação contínua em testes que rodem exatamente à meia-noite local: podem falhar sem defeito no programa.

## 4. Antes de distribuir

- [ ] Aumentar `version` em `pyproject.toml` a cada pacote novo.
- [ ] Executar `packaging/test.sh`, que precisa de Docker ou Podman.
- [ ] Escolher uma licença. Sem ela, outras pessoas podem ler o código, mas não têm permissão para reutilizá-lo.

## 5. Limpeza opcional

- [ ] Remover as pastas de trabalho em `.claude/worktrees/` e as ramificações `p2/*`, depois de conferir que não há nada sem commit.
- [ ] Apagar `data/recordings.sqlite.antes-v2`, a cópia feita na atualização, depois de confirmar que as gravações antigas abrem.
