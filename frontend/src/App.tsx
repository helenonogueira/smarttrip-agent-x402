import { useRef, useState } from 'react'
import type { FormEvent } from 'react'

import { Authenticator } from '@aws-amplify/ui-react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

import { buyerApi } from './api/buyer'
import { isAuthConfigured } from './auth/cognito'

import {
  BUDGET_OPTIONS,
  MAX_BUDGET_UNITS,
  formatUsdc,
} from './types/smarttrip'

import type {
  PaymentResponse,
  TaskResponse,
} from './types/smarttrip'

import './App.css'

const EXAMPLE_PROMPT =
  'Planeje um passeio de barco em Salvador para quatro pessoas, ' +
  'no dia 20 de dezembro de 2026. Sairemos do Mercado Modelo ' +
  'às 14h, de carro, com orçamento de R$ 400 para ingressos. ' +
  'Considere disponibilidade, horários e tempo de deslocamento.'

const STATUS_LABELS: Record<string, string> = {
  CREATED: 'Criada',
  PENDING: 'Pendente',
  RUNNING: 'Em execução',
  COMPLETED: 'Concluída',
  FAILED: 'Falhou',
  BLOCKED: 'Bloqueada',
  CONFIRMED: 'Confirmado',
  SETTLED: 'Liquidado',
  RESERVED: 'Reservado',
  RELEASED: 'Liberado',
  UNKNOWN: 'Aguardando confirmação',
}

const SERVICE_LABELS: Record<string, string> = {
  '/agenda/cotacoes': 'Consulta de agenda',
  '/bilheteria/cotacoes': 'Consulta de bilheteria',
  '/mobilidade/tempo-de-trajeto': 'Consulta de mobilidade',
}

function statusLabel(status: string): string {
  return STATUS_LABELS[status.toUpperCase()] ?? status
}

function Brand() {
  return (
    <div className="brand">
      <div className="brand-icon" aria-hidden="true">
        ✈
      </div>

      <div>
        <h1>SmartTrip</h1>
        <span>Intelligent Travel Agent</span>
      </div>
    </div>
  )
}

function FinancialSummary({ task }: { task: TaskResponse }) {
  const metrics = [
    {
      label: 'Autorizado',
      value: task.budget_limit_units,
      className: '',
    },
    {
      label: 'Consumido',
      value: task.confirmed_units,
      className: 'metric-spent',
    },
    {
      label: 'Pendente',
      value: task.pending_units,
      className: 'metric-pending',
    },
    {
      label: 'Disponível',
      value: task.available_units,
      className: 'metric-available',
    },
  ]

  const usage =
    task.budget_limit_units > 0
      ? Math.min(
          100,
          Math.max(
            0,
            ((task.confirmed_units + task.pending_units) /
              task.budget_limit_units) *
              100,
          ),
        )
      : 0

  return (
    <section className="panel">
      <div className="section-heading">
        <h2>Controle financeiro</h2>
        <span className="tag">x402 · USDC</span>
      </div>

      <div className="metrics-grid">
        {metrics.map((metric) => (
          <div className="metric" key={metric.label}>
            <span>{metric.label}</span>

            <strong className={metric.className}>
              {formatUsdc(metric.value)}
            </strong>

            <small>USDC</small>
          </div>
        ))}
      </div>

      <div className="budget-progress">
        <div className="progress-label">
          <span>Utilização do limite autorizado</span>
          <span>{usage.toFixed(0)}%</span>
        </div>

        <div
          className="progress-track"
          role="progressbar"
          aria-label="Utilização do orçamento"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(usage)}
        >
          <div
            className="progress-fill"
            style={{ width: `${usage}%` }}
          />
        </div>
      </div>

      <p className="helper-text">
        Valores fornecidos pelo backend. O agente não pode
        aumentar o limite autorizado.
      </p>
    </section>
  )
}

function PaymentHistory({
  payments,
}: {
  payments: PaymentResponse[]
}) {
  return (
    <section className="panel">
      <div className="section-heading">
        <h2>Histórico de pagamentos</h2>
        <span className="tag">{payments.length} registros</span>
      </div>

      {payments.length === 0 ? (
        <div className="empty-state">
          Nenhum pagamento registrado para esta solicitação.
        </div>
      ) : (
        <div className="table-wrapper">
          <table>
            <thead>
              <tr>
                <th>Serviço</th>
                <th>Valor</th>
                <th>Status</th>
                <th>Rede</th>
                <th>Transação</th>
              </tr>
            </thead>

            <tbody>
              {payments.map((payment) => (
                <tr key={payment.payment_id}>
                  <td>
                    {SERVICE_LABELS[payment.service] ??
                      payment.service}
                  </td>

                  <td className="amount">
                    {formatUsdc(payment.amount_units)} USDC
                  </td>

                  <td>
                    <span
                      className={`status status-${payment.status.toLowerCase()}`}
                    >
                      {statusLabel(payment.status)}
                    </span>
                  </td>

                  <td>{payment.network}</td>

                  <td>
                    {payment.transaction_hash ? (
                      <code title={payment.transaction_hash}>
                        {payment.transaction_hash.slice(0, 10)}
                        ...
                        {payment.transaction_hash.slice(-6)}
                      </code>
                    ) : (
                      '—'
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

interface DashboardProps {
  onSignOut: () => void
}

function Dashboard({ onSignOut }: DashboardProps) {
  const [prompt, setPrompt] = useState('')
  const [budget, setBudget] = useState(MAX_BUDGET_UNITS)
  const [task, setTask] = useState<TaskResponse | null>(null)
  const [recommendation, setRecommendation] =
    useState<string | null>(null)

  const [payments, setPayments] = useState<PaymentResponse[]>([])
  const [loading, setLoading] = useState(false)
  const [loadingMessage, setLoadingMessage] = useState('')
  const [error, setError] = useState<string | null>(null)

  const requestInProgress = useRef(false)

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()

    if (requestInProgress.current || !prompt.trim()) {
      return
    }

    requestInProgress.current = true

    setLoading(true)
    setError(null)
    setTask(null)
    setRecommendation(null)
    setPayments([])

    let createdTask: TaskResponse | null = null

    try {
      setLoadingMessage('Criando solicitação segura...')

      createdTask = await buyerApi.createTask({
        prompt: prompt.trim(),
        budget_limit_units: budget,
      })

      setTask(createdTask)

      setLoadingMessage(
        'O agente está analisando as opções e realizando consultas...',
      )

      const result = await buyerApi.executeTask(
        createdTask.task_id,
      )

      setTask(result.task)
      setRecommendation(result.recommendation)
      setPayments(result.payments)

      if (result.task.status.toUpperCase() !== 'COMPLETED') {
        setError(
          'A solicitação não foi concluída normalmente. ' +
            'Consulte o estado financeiro apresentado abaixo.',
        )
      }
    } catch (caughtError) {
      const message =
        caughtError instanceof Error
          ? caughtError.message
          : 'Não foi possível concluir a solicitação.'

      setError(message)

      if (createdTask) {
        try {
          const [updatedTask, updatedPayments] =
            await Promise.all([
              buyerApi.getTask(createdTask.task_id),
              buyerApi.getPayments(createdTask.task_id),
            ])

          setTask(updatedTask)
          setPayments(updatedPayments)
        } catch {
          setError(
            `${message} Não foi possível confirmar o estado ` +
              'atual da tarefa. Não repita a solicitação ' +
              'antes de verificar seu estado.',
          )
        }
      }
    } finally {
      requestInProgress.current = false
      setLoading(false)
      setLoadingMessage('')
    }
  }

  return (
    <div className="app-shell">
      <header className="app-header">
        <Brand />

        <div className="header-actions">
          <span className="session-label">
            <span className="online-dot" />
            Sessão autenticada
          </span>

          <button
            className="secondary-button"
            onClick={onSignOut}
            disabled={loading}
          >
            Sair
          </button>
        </div>
      </header>

      <main className="dashboard">
        <section className="hero">
          <span className="eyebrow">
            AGENTIC AI · AUTONOMOUS PAYMENTS
          </span>

          <h2>Sua próxima viagem começa aqui.</h2>

          <p>
            Planejamento inteligente de viagens com consultas
            sob demanda, pagamentos autônomos e controle
            financeiro transparente.
          </p>

          <div className="technology-tags">
            <span>Amazon Bedrock</span>
            <span>Strands Agents</span>
            <span>Protocolo x402</span>
            <span>Base Sepolia</span>
          </div>
        </section>

        <section className="panel">
          <div className="section-heading">
            <h2>Planeje sua viagem</h2>

            <button
              type="button"
              className="text-button"
              onClick={() => setPrompt(EXAMPLE_PROMPT)}
              disabled={loading}
            >
              Usar exemplo
            </button>
          </div>

          <form onSubmit={handleSubmit}>
            <label htmlFor="travel-prompt">
              O que você gostaria de fazer?
            </label>

            <textarea
              id="travel-prompt"
              value={prompt}
              onChange={(event) => setPrompt(event.target.value)}
              placeholder="Informe destino, datas, quantidade de pessoas, preferências e orçamento da viagem..."
              rows={5}
              required
              disabled={loading}
            />

            <fieldset disabled={loading}>
              <legend>
                Limite autorizado para consultas
              </legend>

              <p className="helper-text">
                Este limite é exclusivo para consultas de
                informações. Não corresponde ao orçamento
                da viagem em reais.
              </p>

              <div className="budget-options">
                {BUDGET_OPTIONS.map((option) => (
                  <label
                    key={option.value}
                    className={`budget-option ${
                      budget === option.value
                        ? 'budget-selected'
                        : ''
                    }`}
                  >
                    <input
                      type="radio"
                      name="budget"
                      value={option.value}
                      checked={budget === option.value}
                      onChange={() => setBudget(option.value)}
                    />

                    <strong>{option.label}</strong>

                    <small>{option.description}</small>
                  </label>
                ))}
              </div>
            </fieldset>

            <div className="security-note">
              <span aria-hidden="true">✓</span>
              O agente não pode ultrapassar o limite autorizado.
            </div>

            <button
              type="submit"
              className="primary-button"
              disabled={loading || !prompt.trim()}
            >
              {loading
                ? 'Planejando sua viagem...'
                : 'Planejar minha viagem'}
            </button>
          </form>
        </section>

        {loading && (
          <section
            className="panel loading-panel"
            role="status"
            aria-live="polite"
          >
            <div className="spinner" />

            <div>
              <strong>Agente em execução</strong>
              <p>{loadingMessage}</p>
            </div>
          </section>
        )}

        {error && (
          <div className="error-message" role="alert">
            {error}
          </div>
        )}

        {task && (
          <>
            <section className="task-info">
              <div>
                <span>Identificador da solicitação</span>
                <code>{task.task_id}</code>
              </div>

              <span
                className={`status status-${task.status.toLowerCase()}`}
              >
                {statusLabel(task.status)}
              </span>
            </section>

            {!loading && <FinancialSummary task={task} />}

            {recommendation && (
              <section className="panel">
                <div className="section-heading">
                  <h2>Roteiro recomendado</h2>
                  <span className="tag">SmartTrip AI</span>
                </div>

                <div className="recommendation">
                  <ReactMarkdown
                    remarkPlugins={[remarkGfm]}
                    skipHtml
                    disallowedElements={['img']}
                    components={{
                      table: ({ children }) => (
                        <div className="markdown-table-wrapper">
                          <table>{children}</table>
                        </div>
                      ),
                    }}
                  >
                    {recommendation}
                  </ReactMarkdown>
                </div>
              </section>
            )}

            {!loading && (
              <PaymentHistory payments={payments} />
            )}
          </>
        )}
      </main>

      <footer className="app-footer">
        <strong>SmartTrip</strong>

        <span>
          Agentic AI · AWS · x402 · Ambiente de demonstração
        </span>

        <small>
          Consultas em ambiente de teste. Não representa
          uma reserva turística efetiva.
        </small>
      </footer>
    </div>
  )
}

function App() {
  if (!isAuthConfigured) {
    return (
      <main className="configuration-screen">
        <section className="panel configuration-panel">
          <Brand />

          <h2>Configuração pendente</h2>

          <p>
            A autenticação Cognito ainda não está configurada.
            Configure o User Pool e o App Client para acessar
            o SmartTrip.
          </p>

          <div className="security-note">
            A aplicação permanece protegida até que a
            autenticação seja configurada.
          </div>
        </section>
      </main>
    )
  }

  return (
    <Authenticator
      hideSignUp
      loginMechanisms={['email']}
    >
      {({ signOut }) => (
        <Dashboard onSignOut={() => signOut?.()} />
      )}
    </Authenticator>
  )
}

export default App
