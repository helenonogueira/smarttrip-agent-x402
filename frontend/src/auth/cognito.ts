import { Amplify } from 'aws-amplify'
import { fetchAuthSession } from 'aws-amplify/auth'

const userPoolId = (
  import.meta.env.VITE_COGNITO_USER_POOL_ID ?? ''
).trim()

const userPoolClientId = (
  import.meta.env.VITE_COGNITO_CLIENT_ID ?? ''
).trim()

export const isAuthConfigured = Boolean(
  userPoolId && userPoolClientId,
)

if (isAuthConfigured) {
  Amplify.configure({
    Auth: {
      Cognito: {
        userPoolId,
        userPoolClientId,
        loginWith: {
          email: true,
        },
      },
    },
  })
}

export async function getAccessToken(): Promise<string> {
  const session = await fetchAuthSession()
  const token = session.tokens?.accessToken?.toString()

  if (!token) {
    throw new Error(
      'Sessão inválida ou expirada. Entre novamente.',
    )
  }

  return token
}
