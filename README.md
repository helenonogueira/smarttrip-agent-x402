
# SmartTrip Agent

Assistente inteligente de planejamento de viagens com
pagamentos autônomos utilizando x402 v2, Base Sepolia
e Amazon Web Services (AWS).

## Status do projeto

Em desenvolvimento — configuração inicial do ambiente.

## 1. Sobre o projeto

O SmartTrip Agent é um projeto desenvolvido para o
desafio individual de Agentic Payments da Fellowship
AI/R, na trilha de Viagens.

A aplicação utiliza inteligência artificial para
planejar roteiros turísticos considerando preferências,
orçamento, disponibilidade de atrações e tempo de
deslocamento.

O agente avalia quando informações gratuitas são
suficientes e quando vale a pena adquirir informações
complementares por meio de micropagamentos.

Os dados turísticos são fictícios. Os pagamentos
serão realizados com USDC de teste na Base Sepolia.

## 2. Problema de negócio

Planejar uma viagem envolve decisões que dependem de
informações como:

- Preços de atrações.
- Horários de funcionamento.
- Disponibilidade de ingressos.
- Quantidade de viajantes.
- Tempo de deslocamento.
- Orçamento disponível.

Informações desatualizadas ou incompletas podem gerar
roteiros inviáveis, gastos desnecessários e perda de tempo.

## 3. Solução proposta

O SmartTrip Agent utiliza um agente de inteligência
artificial capaz de comparar fornecedores de informações,
avaliar a utilidade de uma consulta paga e adquirir
somente os dados necessários para responder ao usuário.

A aplicação será dividida em dois componentes principais:

- Seller: API responsável pela comercialização de
  informações turísticas utilizando x402.
- Buyer: agente responsável por avaliar, adquirir e
  utilizar essas informações.

O orçamento de consultas será configurado antes da
execução de cada tarefa e controlado exclusivamente
pelo backend.

## 4. Tecnologias

| Componente | Tecnologia |
|---|---|
| Frontend | React, TypeScript e Vite |
| Seller | Node.js, TypeScript e Express |
| Buyer | Python e Strands Agents |
| Inteligência artificial | Amazon Bedrock |
| Runtime | Amazon Bedrock AgentCore |
| Autenticação | Amazon Cognito |
| Banco de dados | Amazon DynamoDB |
| Carteira digital | AWS KMS |
| Protocolo de pagamento | x402 v2 |
| Blockchain | Base Sepolia |
| Moeda | USDC de teste |
| Infraestrutura | AWS CDK |
| Versionamento | Git e GitHub |
| Validação automatizada | GitHub Actions |

## 5. Serviços disponíveis

### Endpoints gratuitos planejados

| Método | Endpoint | Finalidade |
|---|---|---|
| GET | /health | Verificar disponibilidade da API |
| GET | /atracoes | Consultar atrações públicas |
| GET | /ofertas | Consultar informações sobre os fornecedores |

### Endpoints pagos

| Método | Endpoint | Preço por consulta |
|---|---|---|
| GET | /agenda/cotacoes | 0,01 USDC |
| GET | /bilheteria/cotacoes | 0,03 USDC |
| GET | /mobilidade/tempo-de-trajeto | 0,02 USDC |

A agenda fornece sessões e preços atualizados diariamente.

A bilheteria fornece preços finais, horários e
disponibilidade de vagas por sessão.

O serviço de mobilidade fornece estimativas de
deslocamento entre atrações.

Todos os pagamentos da demonstração utilizarão
USDC de teste na Base Sepolia.

## 6. Controle de orçamento

O orçamento padrão será de 0,05 USDC por tarefa.

O usuário poderá configurar o teto antes da execução,
por meio das opções avançadas da aplicação.

Regras:

- Orçamento zero desativa compras.
- O agente não pode alterar o orçamento autorizado.
- Mensagens do chat não podem aumentar o limite.
- O backend valida cada pagamento antes da assinatura.
- Reservas pendentes reduzem o saldo disponível.
- Gastos confirmados serão registrados.
- Compras duplicadas devem ser evitadas.

Os preços dos passeios serão apresentados em BRL.
Os custos das consultas serão apresentados em USDC.

## 7. Segurança

A solução utilizará:

- Amazon Cognito com cadastro somente por convite.
- Validação de tokens de acesso no backend.
- AWS KMS para custódia da chave de assinatura.
- Permissões IAM de privilégio mínimo.
- Validação de rede, ativo, destinatário e valor.
- Controle de orçamento independente do modelo de IA.
- Registro e auditoria das operações financeiras.

As rotas do seller serão acessíveis a clientes x402
sem autenticação Cognito.

Nenhuma chave privada será armazenada no código,
em arquivos de configuração, prompts ou logs.

## 8. Estrutura do repositório

    smarttrip-agent-x402/
    ├── .github/
    ├── .semgrep/
    ├── buyer/
    │   ├── agent/
    │   ├── api/
    │   ├── services/
    │   ├── tests/
    │   └── tools/
    ├── seller/
    │   ├── src/
    │   └── tests/
    ├── frontend/
    ├── infra/
    ├── scripts/
    ├── tests/
    ├── docs/
    ├── AGENTS.md
    ├── .env.example
    └── README.md

## 9. Pré-requisitos

- Git
- GitHub CLI
- Node.js 24
- Python 3.12
- uv
- Docker e Docker Compose
- AWS CLI v2
- AWS CDK v2
- Conta AWS com permissões adequadas

## 10. Configuração inicial

Clone o repositório:

    git clone https://github.com/helenonogueira/smarttrip-agent-x402.git

    cd smarttrip-agent-x402

Instale o Python utilizado pelo projeto:

    uv python install 3.12

Crie o ambiente virtual do buyer:

    uv venv buyer/.venv --python 3.12

No Windows PowerShell, ative o ambiente:

    .\buyer\.venv\Scripts\Activate.ps1

Crie a configuração local:

    Copy-Item .env.example .env

Os valores de exemplo deverão ser substituídos pelas
configurações correspondentes ao ambiente utilizado.

As instruções de instalação das dependências e execução
dos serviços serão adicionadas durante a implementação.

## 11. Cenários de validação

### Compra útil

Demonstrar que uma informação paga modifica o roteiro
recomendado pelo agente.

Alterar uma condição do pedido e demonstrar quando
o fornecedor concorrente se torna mais adequado.

### Teto insuficiente

Executar o mesmo pedido com dois orçamentos:

- 0,05 USDC.
- 0,03 USDC.

No segundo cenário, após uma consulta de 0,03 USDC,
uma consulta adicional de 0,02 USDC deverá ser
bloqueada antes da assinatura.

### Dados gratuitos suficientes

Demonstrar que o agente consegue responder corretamente
sem realizar pagamentos, mesmo com orçamento disponível.

### Acesso não autorizado

Demonstrar que uma requisição sem token de acesso
retorna HTTP 401, sem criar tarefas ou iniciar pagamentos.

Repetir o pedido com uma conta convidada e autenticada.

## 12. Indicador de negócio (KPI)

Percentual de roteiros que atendem às preferências
do viajante dentro do orçamento e dos horários
disponíveis.

A avaliação comparará uma estratégia inicial com a
solução proposta utilizando os mesmos casos simulados.

Os gastos com consultas serão apresentados separadamente.

Resultados: pendentes de implementação e avaliação.

## 13. Viabilidade econômica

Será realizada uma simulação de um endpoint na Base
Mainnet, considerando dois volumes mensais de consultas.

A análise incluirá:

- Receita mensal.
- Custos fixos e variáveis.
- Custos do seller.
- Custos do buyer.
- Resultado financeiro.
- Custo por consulta.
- Preço de equilíbrio.

A análise será exclusivamente teórica.

## 14. Deploy na AWS

A infraestrutura será definida utilizando AWS CDK.

O deploy será realizado manualmente pelo terminal.

Os workflows do GitHub serão utilizados exclusivamente
para validação de código, testes, build e segurança.

Nenhum workflow realizará deploy na AWS.

Instruções de deploy e URL da aplicação: pendentes.

## 15. Documentação

- [Arquitetura](docs/architecture.md)
- [Segurança](docs/security.md)
- [Viabilidade econômica](docs/economics.md)
- [Instruções para agentes](AGENTS.md)

## 16. Roadmap

- [x] Criação do repositório.
- [x] Configuração inicial do ambiente.
- [x] Estrutura de diretórios.
- [ ] Configuração dos workflows.
- [ ] Implementação do seller.
- [ ] Configuração da carteira AWS KMS.
- [ ] Primeira compra utilizando x402.
- [ ] Controle de orçamento.
- [ ] Implementação do buyer.
- [ ] Frontend e autenticação.
- [ ] Deploy manual na AWS.
- [ ] Testes e evidências.
- [ ] Avaliação do KPI.
- [ ] Análise de viabilidade econômica.

## 17. Referências

- [x402](https://docs.x402.org/)
- [Base](https://docs.base.org/)
- [Circle Faucet](https://faucet.circle.com/)
- [AWS KMS](https://aws.amazon.com/kms/)
- [Amazon Bedrock](https://aws.amazon.com/bedrock/)
- [Strands Agents](https://strandsagents.com/)
- [Workshop Agentic Payments](https://github.com/gabrielmissio/Workshops-Agentic-Payments-2026-02)

## 18. Autor

Heleno Nogueira Ferreira Junior

Projeto individual — Fellowship AI/R | Agentic Payments.

[GitHub](https://github.com/helenonogueira)
