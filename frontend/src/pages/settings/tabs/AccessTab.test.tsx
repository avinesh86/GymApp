import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { AccessTab } from './AccessTab'
import { deactivateUser, inviteUser, listUsersPage, removeUserFromGym, sendUserPasswordReset } from '../../../api/settings'

vi.mock('../../../api/settings')
vi.mock('../../../hooks/useAuth', () => ({ useAuth: () => ({ user: { id: 1 } }) }))
vi.mock('react-hot-toast', () => ({ default: { success: vi.fn(), error: vi.fn() } }))

/** As fitops_exception_handler sends every refusal. */
const refused = (detail: object) => ({ response: { data: { error: true, status_code: 400, detail } } })

const person = { first_name: 'Sam', last_name: 'Shared', role: 'instructor', is_active: true }

beforeEach(async () => {
  vi.clearAllMocks()
  vi.mocked(listUsersPage).mockResolvedValue({
    count: 3, next: null, previous: null,
    results: [{ ...person, id: 1, email: 'me@test.com', role: 'admin' }, { ...person, id: 5, email: 'sam@test.com' },
      { ...person, id: 7, email: 'wait@test.com', first_name: '', last_name: '', invited: true }],
  } as never)
  render(<QueryClientProvider client={new QueryClient()}><AccessTab /></QueryClientProvider>)
  await screen.findByText('sam@test.com')
})

describe('AccessTab', () => {
  it('says why a login used at another gym cannot be turned off', async () => {
    vi.mocked(deactivateUser).mockRejectedValue(refused({ is_active: ['Remove them from this gym instead.'] }))
    await userEvent.click(screen.getByRole('button', { name: 'Deactivate sam@test.com' }))
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'Failed to deactivate user: Remove them from this gym instead.', expect.anything()))
  })

  it('says what removing someone does, and only does it once confirmed', async () => {
    vi.mocked(removeUserFromGym).mockResolvedValue()
    const remove = screen.getByRole('button', { name: 'Remove sam@test.com from this gym' })
    await userEvent.click(remove)
    expect(screen.getByRole('dialog')).toHaveTextContent('their login is turned off too')
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(removeUserFromGym).not.toHaveBeenCalled()

    await userEvent.click(remove)
    await userEvent.click(screen.getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(removeUserFromGym).toHaveBeenCalledWith(5))
  })

  it('does not offer to remove or turn off yourself', () => {
    const own = within(screen.getByText('me@test.com').closest('tr')!)
    expect(own.queryByRole('button', { name: /Remove|Deactivate/ })).not.toBeInTheDocument()
  })

  it.each([
    [{ invite_sent: true }, 'success', 'Invite sent to new@test.com'],
    [{ invite_sent: true, must_accept: true }, 'success',
      "new@test.com already has a login, so they'll get an email to accept first."],
    [{ restored: true }, 'success', 'new@test.com is back in this gym'],
    [{ restored: true, invite_sent: true }, 'success', 'new@test.com is back in this gym. Invite sent again.'],
    [{ invite_sent: false }, 'error', "User added, but the invite email couldn't be sent. Use the send button beside their name to try again."],
  ] as const)('invites without a password, and says what happened (%o)', async (result, kind, message) => {
    vi.mocked(inviteUser).mockResolvedValue(result as never)
    await userEvent.click(screen.getByRole('button', { name: 'Invite User' }))
    expect(screen.queryByLabelText(/password/i, { selector: 'input' })).not.toBeInTheDocument()
    await userEvent.type(screen.getByLabelText(/Email/), 'new@test.com')
    await userEvent.click(screen.getByRole('button', { name: 'Send Invite' }))
    await waitFor(() => expect(vi.mocked(toast[kind]).mock.calls[0][0]).toBe(message))
  })

  it('shows who has yet to accept, and can send the invite again or cancel it', async () => {
    vi.mocked(sendUserPasswordReset).mockResolvedValue()
    vi.mocked(removeUserFromGym).mockResolvedValue()
    const row = within(screen.getByText('wait@test.com').closest('tr')!)
    expect(row.getByText('Waiting to accept')).toBeInTheDocument()
    expect(row.queryByRole('button', { name: /Deactivate|Reactivate|password/ })).not.toBeInTheDocument()

    await userEvent.click(row.getByRole('button', { name: 'Send invite again to wait@test.com' }))
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Invite sent again'))

    await userEvent.click(row.getByRole('button', { name: 'Cancel invite to wait@test.com' }))
    await userEvent.click(screen.getByRole('button', { name: 'Cancel invite' }))
    await waitFor(() => expect(removeUserFromGym).toHaveBeenCalledWith(7))
    expect(toast.success).toHaveBeenLastCalledWith('Invite cancelled')
  })

  it('says when that email already has a login', async () => {
    vi.mocked(inviteUser).mockRejectedValue(refused({ email: ['Add them on the Staff page instead.'] }))
    await userEvent.click(screen.getByRole('button', { name: 'Invite User' }))
    expect(screen.getByRole('button', { name: 'Send Invite' })).toBeDisabled()
    await userEvent.type(screen.getByLabelText(/Email/), 'else@test.com')
    await userEvent.click(screen.getByRole('button', { name: 'Send Invite' }))
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'Failed to add user: Add them on the Staff page instead.', expect.anything()))
  })

  it('does not claim a reset link was sent when it was not', async () => {
    vi.mocked(sendUserPasswordReset).mockRejectedValue({ response: { status: 502, data: { detail: "The email couldn't be sent." } } })
    await userEvent.click(screen.getByRole('button', { name: 'Send password reset link to sam@test.com' }))
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        "Failed to send reset link: The email couldn't be sent.", expect.anything()))
    expect(toast.success).not.toHaveBeenCalled()
  })
})
