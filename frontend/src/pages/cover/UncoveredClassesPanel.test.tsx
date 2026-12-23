import { useState } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import toast from 'react-hot-toast'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { UncoveredClassesPanel } from './UncoveredClassesPanel'
import { assignInstructor, cancelEvent, listUncoveredClasses } from '../../api/timetable'

vi.mock('react-hot-toast', () => ({ default: { success: vi.fn(), error: vi.fn() } }))
vi.mock('../../api/timetable', () => ({
  listUncoveredClasses: vi.fn(), assignInstructor: vi.fn(), cancelEvent: vi.fn(),
}))

const spin = {
  id: 7, class_type_name: 'Spin', date: '2026-06-09', start_time: '09:00', site_name: 'Studio 1',
  instructor: 1, instructor_name: 'Alex Away', attendance_count: 12,
}
const yoga = { ...spin, id: 8, class_type_name: 'Yoga', instructor: null, instructor_name: null, attendance_count: null }

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}><UncoveredClassesPanel /></QueryClientProvider>,
  )
}

describe('UncoveredClassesPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(listUncoveredClasses).mockResolvedValue({
      count: 2, results: [spin, yoga],
      teachers: [
        { id: 1, name: 'Alex Away', active: true }, { id: 2, name: 'Cam Cover', active: true },
        { id: 3, name: 'Lee Left', active: false },
      ],
    } as never)
  })

  it('shows who was away and how many came', async () => {
    renderPanel()
    expect(await screen.findByText('Finished classes with no confirmed instructor (2)')).toBeInTheDocument()
    expect(screen.getByText('Cover was needed for Alex Away · 12 attended')).toBeInTheDocument()
    expect(screen.getByText('No instructor was assigned')).toBeInTheDocument()
  })

  it('records who taught the class', async () => {
    vi.mocked(assignInstructor).mockResolvedValue({} as never)
    renderPanel()
    const select = await screen.findByLabelText('Who taught Spin, Tue 9 Jun at 09:00?')
    expect(within(select).getByRole('option', { name: 'Alex Away (taught it after all)' })).toBeInTheDocument()
    // Listed once, not again under their plain name.
    expect(within(select).queryByRole('option', { name: 'Alex Away' })).not.toBeInTheDocument()

    expect(within(select).getByRole('option', { name: 'Lee Left (inactive)' })).toBeInTheDocument()

    const confirm = screen.getByRole('button', { name: 'Confirm who taught Spin, Tue 9 Jun at 09:00' })
    expect(confirm).toBeDisabled()
    await userEvent.selectOptions(select, 'Cam Cover')
    await userEvent.click(confirm)

    await waitFor(() => expect(assignInstructor).toHaveBeenCalledWith(7, 2, false))
    // Keyboard focus moves somewhere that will still be there.
    expect(screen.getByRole('heading', { name: /Finished classes/ })).toHaveFocus()
  })

  it('says why a class could not be saved', async () => {
    vi.mocked(assignInstructor).mockRejectedValue({ response: { data: { detail: 'This class was cancelled.' } } })
    renderPanel()
    await userEvent.selectOptions(await screen.findByLabelText(/Who taught Spin/), 'Cam Cover')
    await userEvent.click(screen.getByRole('button', { name: /Confirm who taught Spin/ }))
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('This class was cancelled.'))
    expect(listUncoveredClasses).toHaveBeenCalledTimes(2)
  })

  it('starts with five and shows the rest when asked', async () => {
    vi.mocked(listUncoveredClasses).mockResolvedValue({
      count: 7, teachers: [], results: Array.from({ length: 7 }, (_, i) => ({ ...spin, id: i + 1 })),
    } as never)
    renderPanel()
    await screen.findByText(/no confirmed instructor \(7\)/)
    expect(screen.getAllByRole('listitem')).toHaveLength(5)
    await userEvent.click(screen.getByRole('button', { name: 'Show 2 more' }))
    expect(screen.getAllByRole('listitem')).toHaveLength(7)
    expect(screen.getAllByRole('combobox')[5]).toHaveFocus()
  })

  it('loads older classes when asked, back to the oldest', async () => {
    vi.mocked(listUncoveredClasses).mockImplementation(async (limit = 50) => ({
      count: 60, teachers: [], results: Array.from({ length: Math.min(limit, 60) }, (_, i) => ({ ...spin, id: i + 1 })),
    }) as never)
    renderPanel()
    await userEvent.click(await screen.findByRole('button', { name: 'Show 45 more' }))
    await userEvent.click(screen.getByRole('button', { name: 'Show 10 more' }))
    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(60))
    expect(listUncoveredClasses).toHaveBeenLastCalledWith(100)
    expect(screen.queryByRole('button', { name: /^Show/ })).not.toBeInTheDocument()
  })

  it('lets the manager add the cover bonus, but not for the original instructor', async () => {
    vi.mocked(listUncoveredClasses).mockResolvedValue({
      count: 1, results: [{ ...spin, cover_bonus_available: '20.00' }],
      teachers: [{ id: 1, name: 'Alex Away', active: true }, { id: 2, name: 'Cam Cover', active: true }],
    } as never)
    vi.mocked(assignInstructor).mockResolvedValue({} as never)
    renderPanel()
    const select = await screen.findByLabelText(/Who taught Spin/)
    await userEvent.selectOptions(select, 'Alex Away (taught it after all)')
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()

    await userEvent.selectOptions(select, 'Cam Cover')
    const bonus = screen.getByRole('checkbox', { name: /Add the \$20.00 cover bonus for Spin/ })
    expect(bonus).not.toBeChecked()
    await userEvent.click(bonus)
    await userEvent.click(screen.getByRole('button', { name: /Confirm who taught Spin/ }))
    await waitFor(() => expect(assignInstructor).toHaveBeenCalledWith(7, 2, true))
  })

  it('does not take focus back once the last class is settled', async () => {
    vi.mocked(listUncoveredClasses)
      .mockResolvedValueOnce({ count: 1, results: [spin], teachers: [{ id: 2, name: 'Cam Cover', active: true }] } as never)
      .mockResolvedValue({ count: 0, results: [], teachers: [] })
    vi.mocked(assignInstructor).mockResolvedValue({} as never)
    function Board() {
      const [text, setText] = useState('')
      return <><UncoveredClassesPanel /><input aria-label="Reason" value={text} onChange={(e) => setText(e.target.value)} /></>
    }
    render(<QueryClientProvider client={new QueryClient()}><Board /></QueryClientProvider>)
    await userEvent.selectOptions(await screen.findByLabelText(/Who taught Spin/), 'Cam Cover')
    await userEvent.click(screen.getByRole('button', { name: /Confirm who taught Spin/ }))
    expect(await screen.findByText(/Every finished class now has/)).toHaveFocus()
    await userEvent.type(screen.getByLabelText('Reason'), 'hello')
    expect(screen.getByLabelText('Reason')).toHaveValue('hello')
  })

  it('confirms when the last class is settled', async () => {
    vi.mocked(listUncoveredClasses)
      .mockResolvedValueOnce({ count: 1, results: [spin], teachers: [{ id: 2, name: 'Cam Cover', active: true }] } as never)
      .mockResolvedValue({ count: 0, results: [], teachers: [] })
    vi.mocked(assignInstructor).mockResolvedValue({} as never)
    renderPanel()
    await userEvent.selectOptions(await screen.findByLabelText(/Who taught Spin/), 'Cam Cover')
    await userEvent.click(screen.getByRole('button', { name: /Confirm who taught Spin/ }))
    const done = await screen.findByText('Every finished class now has a confirmed instructor.')
    expect(done).toHaveFocus()
  })

  it('remembers who was taken off the class', async () => {
    vi.mocked(listUncoveredClasses).mockResolvedValue({
      count: 1, teachers: [], results: [{ ...yoga, original_instructor_name: 'Alex Away' }],
    } as never)
    renderPanel()
    expect(await screen.findByText('Cover was needed for Alex Away')).toBeInTheDocument()
  })

  it('points out recorded attendance before marking a class as not run', async () => {
    renderPanel()
    await userEvent.click(await screen.findByRole('button', { name: /Didn't run: Spin/ }))
    expect(screen.getByText(/recorded attendance is 12/)).toBeInTheDocument()
  })

  it('asks before marking a class as not run', async () => {
    vi.mocked(cancelEvent).mockResolvedValue({} as never)
    renderPanel()
    await userEvent.click(await screen.findByRole('button', { name: /Didn't run: Yoga/ }))
    expect(cancelEvent).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Mark as not run' }))
    await waitFor(() => expect(cancelEvent).toHaveBeenCalledWith(8, 'Class did not run'))
  })

  it('takes no space when there is nothing to settle', async () => {
    vi.mocked(listUncoveredClasses).mockResolvedValue({ count: 0, results: [], teachers: [] })
    const { container } = renderPanel()
    await waitFor(() => expect(listUncoveredClasses).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })

  it('says so when the list could not be loaded', async () => {
    vi.mocked(listUncoveredClasses).mockRejectedValue(new Error('down'))
    renderPanel()
    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't check for finished classes")
  })
})
