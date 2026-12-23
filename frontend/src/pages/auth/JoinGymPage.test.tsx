import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { JoinGymPage } from './JoinGymPage'
import { getJoinInvite, joinGym } from '../../api/auth'

vi.mock('../../api/auth')

const invite = { valid: true, gym: 'This Gym', email: 'sam@test.com', needs_password: false }

function open(info: object) {
  vi.mocked(getJoinInvite).mockResolvedValue(info as never)
  render(<MemoryRouter initialEntries={['/join?token=a%3Ab']}><JoinGymPage /></MemoryRouter>)
}

const join = () => screen.findByRole('button', { name: 'Join This Gym' })

beforeEach(() => vi.clearAllMocks())

describe('JoinGymPage', () => {
  it('joins with one click when the login is already theirs', async () => {
    vi.mocked(joinGym).mockResolvedValue()
    open(invite)
    await userEvent.click(await join())
    expect(joinGym).toHaveBeenCalledWith('a:b', undefined)
    expect(await screen.findByText("You've joined This Gym")).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Go to sign in' })).toBeInTheDocument()
  })

  it('asks for a new password when the email was never confirmed', async () => {
    vi.mocked(joinGym).mockResolvedValue()
    open({ ...invite, needs_password: true })
    await join()
    await userEvent.type(screen.getByLabelText('New password'), 'N3w-password!')
    await userEvent.type(screen.getByLabelText('Confirm password'), 'different')
    await userEvent.click(await join())
    expect(screen.getByRole('alert')).toHaveTextContent('do not match')
    expect(joinGym).not.toHaveBeenCalled()

    await userEvent.clear(screen.getByLabelText('Confirm password'))
    await userEvent.type(screen.getByLabelText('Confirm password'), 'N3w-password!')
    await userEvent.click(await join())
    expect(joinGym).toHaveBeenCalledWith('a:b', 'N3w-password!')
  })

  it.each([
    [{ password: ['Too common.'] }, 'Too common.'],
    [{ detail: 'Your login has been turned off by another gym.' }, 'turned off by another gym'],
    [undefined, "Couldn't join"],
  ])('says why it did not work', async (data, message) => {
    vi.mocked(joinGym).mockRejectedValue(data ? { response: { data } } : new Error('offline'))
    open(invite)
    await userEvent.click(await join())
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(message))
  })

  it('does not call a link dead just because we could not check it', async () => {
    vi.mocked(getJoinInvite).mockRejectedValueOnce(new Error('offline')).mockResolvedValue(invite)
    render(<MemoryRouter initialEntries={['/join?token=a%3Ab']}><JoinGymPage /></MemoryRouter>)
    expect(await screen.findByRole('alert')).toHaveTextContent('Check your connection')
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await join()).toBeInTheDocument()
  })

  it('says what to do about a link that cannot be used', async () => {
    open({ valid: false })
    expect(await screen.findByText(/Ask the gym to send the invite again/)).toBeInTheDocument()
  })
})
