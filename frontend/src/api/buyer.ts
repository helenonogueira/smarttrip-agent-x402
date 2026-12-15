import { getAccessToken } from '../auth/cognito'

import type {
  CreateTaskRequest,
  ExecuteTaskResponse,
  PaymentResponse,
  TaskResponse,
} from '../types/smarttrip'

const API_URL = (
  import.meta.env.VITE_BUYER_API_URL ||
  'http://localhost:8000'
).replace(/\/+$/, '')

export class BuyerApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'BuyerApiError'
    this.status = status
  }
}

async function request<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const token = await getAccessToken()

  const headers = new Headers(options.headers)

  headers.set('Authorization', `Bearer ${token}`)
  headers.set('Accept', 'application/json')

  if (options.body !== undefined) {
    headers.set('Content-Type', 'application/json')
  }

  const response = await fetch(`${API_URL}${path}`, {
    ...options,
    headers,
  })

  if (!response.ok) {
    let message: string

    switch (response.status) {
      case 401:
        message = 'Sessão inválida ou expirada.'
        break

      case 403:
        message = 'Acesso não autorizado.'
        break

      case 404:
        message = 'Solicitação não encontrada.'
        break

      case 409:
        message =
          'Esta solicitação não pode ser executada novamente.'
        break

      case 422:
        message = 'Verifique os dados informados.'
        break

      case 503:
        message =
          'Serviço temporariamente indisponível.'
        break

      default:
        message =
          'Não foi possível concluir a solicitação.'
    }

    throw new BuyerApiError(message, response.status)
  }

  return (await response.json()) as T
}

export const buyerApi = {
  createTask(
    payload: CreateTaskRequest,
  ): Promise<TaskResponse> {
    return request<TaskResponse>('/tasks', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  listTasks(): Promise<TaskResponse[]> {
    return request<TaskResponse[]>('/tasks')
  },

  getTask(taskId: string): Promise<TaskResponse> {
    return request<TaskResponse>(
      `/tasks/${encodeURIComponent(taskId)}`,
    )
  },

  executeTask(
    taskId: string,
  ): Promise<ExecuteTaskResponse> {
    return request<ExecuteTaskResponse>(
      `/tasks/${encodeURIComponent(taskId)}/execute`,
      {
        method: 'POST',
      },
    )
  },

  getPayments(
    taskId: string,
  ): Promise<PaymentResponse[]> {
    return request<PaymentResponse[]>(
      `/tasks/${encodeURIComponent(taskId)}/payments`,
    )
  },
}
