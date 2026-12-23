import React, { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { format } from 'date-fns'
import { AlertTriangle } from 'lucide-react'
import {
  assignInstructor, cancelEvent, listUncoveredClasses, type UncoveredClasses,
} from '../../api/timetable'
import type { TimetableEvent } from '../../types'
import { Button } from '../../components/ui/Button'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { parseDateOnly } from '../../lib/gymTime'

/** Under 'timetable-events' so any change to a class refreshes it too. */
export const UNCOVERED_KEY = ['timetable-events', 'uncovered']

/**
 * Finished classes nobody is confirmed as having taught.
 *
 * They stay off every invoice until a manager says who taught, so the
 * instructor who was away isn't paid for them.
 */
export function UncoveredClassesPanel() {
  const { data, isError, refetch } = useQuery({ queryKey: UNCOVERED_KEY, queryFn: listUncoveredClasses })

  if (isError) {
    return (
      <div className="mb-8 flex flex-wrap items-center gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
        Couldn't check for finished classes that had no cover.
        <Button size="sm" variant="secondary" onClick={() => refetch()}>Try again</Button>
      </div>
    )
  }
  if (!data || data.count === 0) return null

  return (
    <section className="mb-8 rounded-xl border border-red-200 bg-white" aria-labelledby="uncovered-heading">
      <div className="border-b border-red-100 bg-red-50 px-4 py-3 rounded-t-xl">
        <h2 id="uncovered-heading" className="flex items-center gap-2 text-sm font-semibold text-red-800">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          Finished classes with no confirmed instructor ({data.count})
        </h2>
        <p className="mt-1 text-xs text-red-700">
          These aren't on anyone's invoice. Choose who taught each class, or mark it as not run.
        </p>
      </div>
      <ul className="divide-y divide-gray-100">
        {data.results.map((event) => (
          <UncoveredRow key={event.id} event={event} teachers={data.teachers} />
        ))}
      </ul>
      {data.count > data.results.length && (
        <p className="border-t border-gray-100 px-4 py-2 text-xs text-gray-500">
          Showing the latest {data.results.length}. Older ones appear as you settle these.
        </p>
      )}
    </section>
  )
}

function UncoveredRow({ event, teachers }: { event: TimetableEvent; teachers: UncoveredClasses['teachers'] }) {
  const queryClient = useQueryClient()
  const [taughtBy, setTaughtBy] = useState('')
  const [confirmingNotRun, setConfirmingNotRun] = useState(false)
  const label = `${event.class_type_name}, ${format(parseDateOnly(event.date), 'EEE d MMM')}`

  function refresh() {
    queryClient.invalidateQueries({ queryKey: ['timetable-events'] })
    queryClient.invalidateQueries({ queryKey: ['cover-requests'] })
    queryClient.invalidateQueries({ queryKey: ['attendance'] })
  }

  const { mutate: confirmTeacher, isPending: isConfirming } = useMutation({
    mutationFn: () => assignInstructor(event.id, Number(taughtBy)),
    onSuccess: () => { refresh(); toast.success('Instructor confirmed') },
    onError: () => toast.error('Failed to save who taught this class'),
  })
  const { mutate: markNotRun, isPending: isCancelling } = useMutation({
    mutationFn: () => cancelEvent(event.id, 'Class did not run'),
    onSuccess: () => { setConfirmingNotRun(false); refresh(); toast.success('Class marked as not run') },
    onError: () => toast.error('Failed to update this class'),
  })

  const others = teachers.filter((s) => s.id !== event.instructor)

  return (
    <li className="flex flex-col gap-3 px-4 py-3 lg:flex-row lg:items-center lg:justify-between">
      <div className="min-w-0">
        <p className="text-sm font-semibold text-gray-900">{event.class_type_name}</p>
        <p className="text-xs text-gray-500">
          {format(parseDateOnly(event.date), 'EEE d MMM yyyy')} · {event.start_time}
          {event.site_name ? ` · ${event.site_name}` : ''}
        </p>
        <p className="text-xs text-gray-500">
          {event.instructor_name ? `Cover was needed for ${event.instructor_name}` : 'No instructor was assigned'}
          {event.attendance_count != null ? ` · ${event.attendance_count} attended` : ''}
        </p>
      </div>
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <select
          aria-label={`Who taught ${label}?`}
          value={taughtBy}
          onChange={(e) => setTaughtBy(e.target.value)}
          className="w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-cyan-500 sm:w-56"
        >
          <option value="">Who taught it?</option>
          {others.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          {event.instructor && (
            <option value={event.instructor}>{event.instructor_name} (taught it after all)</option>
          )}
        </select>
        <div className="flex gap-2">
          <Button size="sm" disabled={!taughtBy} isLoading={isConfirming} onClick={() => confirmTeacher()}>
            Confirm
          </Button>
          <Button size="sm" variant="secondary" onClick={() => setConfirmingNotRun(true)}>
            Didn't run
          </Button>
        </div>
      </div>
      <ConfirmDialog
        isOpen={confirmingNotRun}
        onClose={() => setConfirmingNotRun(false)}
        onConfirm={() => markNotRun()}
        title="Class didn't run?"
        message={`${label} will be marked as cancelled, and nobody will be paid for it.`}
        confirmLabel="Mark as not run"
        cancelLabel="Go back"
        isLoading={isCancelling}
      />
    </li>
  )
}
