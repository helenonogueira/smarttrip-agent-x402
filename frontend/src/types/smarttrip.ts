export interface CreateTaskRequest {
  prompt: string
  budget_limit_units: number
}

export interface TaskResponse {
  task_id: string
  prompt: string
  status: string
  budget_limit_units: number
  confirmed_units: number
  pending_units: number
  available_units: number
  created_at: string
  updated_at: string
}

export interface PaymentResponse {
  payment_id: string
  service: string
  amount_units: number
  status: string
  network: string
  transaction_hash: string | null
  created_at: string
  updated_at: string
}

export interface ExecuteTaskResponse {
  task: TaskResponse
  recommendation: string | null
  payments: PaymentResponse[]
}

export const MAX_BUDGET_UNITS = 50_000

export const BUDGET_OPTIONS = [
  {
    value: 0,
    label: '0 USDC',
    description: 'Somente consultas gratuitas',
  },
  {
    value: 10_000,
    label: '0,01 USDC',
    description: 'Limite reduzido',
  },
  {
    value: 30_000,
    label: '0,03 USDC',
    description: 'Limite intermediário',
  },
  {
    value: 50_000,
    label: '0,05 USDC',
    description: 'Limite máximo autorizado',
  },
] as const

export function formatUsdc(units: number): string {
  return (units / 1_000_000).toLocaleString('pt-BR', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  })
}
