import { useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { getJoinInvite, joinGym, type JoinInvite } from '../../api/auth'
import { Button } from '../../components/ui/Button'
import { Input } from '../../components/ui/Input'

/**
 * Public page for the link sent to someone who already has a login when
 * another gym adds them (/join?token=…).
 */
export function JoinGymPage() {
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const token = params.get('token') ?? ''

  const [invite, setInvite] = useState<JoinInvite | null>(null)
  const [offline, setOffline] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [isSaving, setIsSaving] = useState(false)
  const [done, setDone] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let active = true
    setOffline(false)
    getJoinInvite(token).then(
      (info) => active && setInvite(info),
      () => active && setOffline(true),
    )
    return () => {
      active = false
    }
  }, [token, attempt])

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault()
    setError('')
    if (invite?.needs_password && password.length < 8) {
      setError('Password must be at least 8 characters.')
      return
    }
    if (invite?.needs_password && password !== confirm) {
      setError('Passwords do not match.')
      return
    }
    setIsSaving(true)
    try {
      await joinGym(token, invite?.needs_password ? password : undefined)
      setDone(true)
    } catch (err) {
      const data = (err as { response?: { data?: { password?: string[]; detail?: string } } })?.response?.data
      setError(data?.password?.join(' ') ?? data?.detail ?? "Couldn't join. Check your connection and try again.")
    } finally {
      setIsSaving(false)
    }
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-[#F0F2F5] px-4">
      <div className="w-full max-w-sm bg-white rounded-2xl shadow-sm p-8">
        {offline ? (
          <div className="text-center" role="alert">
            <h1 className="text-lg font-semibold text-gray-900 mb-2">Couldn't check your link</h1>
            <p className="text-sm text-gray-500 mb-6">Check your connection, then try again.</p>
            <Button className="w-full" size="lg" onClick={() => setAttempt((n) => n + 1)}>
              Try again
            </Button>
          </div>
        ) : !invite ? (
          <p className="text-sm text-gray-500 text-center">Checking your link…</p>
        ) : done ? (
          <div className="text-center" role="status">
            <h1 className="text-lg font-semibold text-gray-900 mb-2">You've joined {invite.gym}</h1>
            <p className="text-sm text-gray-500 mb-6">Sign in to open it. If you belong to other gyms, you can pick which one.</p>
            <Button className="w-full" size="lg" onClick={() => navigate('/login', { replace: true })}>
              Go to sign in
            </Button>
          </div>
        ) : !invite.valid ? (
          <div className="text-center">
            <h1 className="text-lg font-semibold text-gray-900 mb-2">This link can't be used</h1>
            <p className="text-sm text-gray-500">
              It has expired, been used or been replaced by a newer one. Ask the gym to send the invite again.
            </p>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="flex flex-col gap-4">
            <div>
              <h1 className="text-lg font-semibold text-gray-900 mb-1">Join {invite.gym}?</h1>
              <p className="text-sm text-gray-500 break-words">
                {invite.needs_password
                  ? `We haven't confirmed yet that ${invite.email} is yours, so choose a new password to keep your login safe. You'll use it at every gym you belong to. Your old one will stop working.`
                  : `It will be added to your login, ${invite.email}. Your password stays the same.`}
              </p>
            </div>
            {invite.needs_password && (
              <>
                <Input
                  label="New password"
                  type="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                  autoComplete="new-password"
                />
                <Input
                  label="Confirm password"
                  type="password"
                  value={confirm}
                  onChange={(e) => setConfirm(e.target.value)}
                  required
                  autoComplete="new-password"
                />
              </>
            )}
            {error && (
              <p role="alert" className="text-sm text-red-600 bg-red-50 border border-red-100 rounded-lg px-3 py-2">
                {error}
              </p>
            )}
            <Button type="submit" isLoading={isSaving} className="w-full" size="lg">
              Join {invite.gym}
            </Button>
          </form>
        )}
      </div>
    </div>
  )
}
