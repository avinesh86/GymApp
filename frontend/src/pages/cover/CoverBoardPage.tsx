import React, { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { Plus, CheckCircle, X, XCircle, AlertTriangle, Send, Users } from 'lucide-react'
import {
  listCoverRequests,
  acceptCoverOffer,
  cancelCoverRequest,
  approveCoverRequest,
  denyCoverRequest,
  deleteCoverRequest,
  getCoverCandidates,
  dispatchCoverOffers,
} from '../../api/cover'
import type { CoverRequest, CoverOffer, CoverCandidate } from '../../types'
import { CoverRequestCard } from './CoverRequestCard'
import { CreateCoverRequestModal } from './CreateCoverRequestModal'
import { CoverBonusOption } from './CoverBonusOption'
import { UncoveredClassesPanel } from './UncoveredClassesPanel'
import { PageHeader } from '../../components/shared/PageHeader'
import { PageSpinner } from '../../components/ui/Spinner'
import { Button } from '../../components/ui/Button'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { Modal } from '../../components/ui/Modal'
import { Badge } from '../../components/ui/Badge'
import { RoleGuard } from '../../components/shared/RoleGuard'
import { SetupGuard } from '../../components/shared/SetupGuard'
import { EmptyState } from '../../components/ui/EmptyState'
import { RefreshCcw } from 'lucide-react'
import { errorDetail } from '../../lib/apiError'

const TIER_LABELS: Record<string, string> = {
  '1': 'First choice',
  '2': 'Second choice',
  '3': 'Wider pool',
}

/** Says why an action failed, and reloads the board: usually someone else has
 *  just accepted, cancelled or settled the same request. */
function useCoverActionFailed() {
  const queryClient = useQueryClient()
  return (error: unknown, fallback: string) => {
    toast.error(errorDetail(error, fallback))
    queryClient.invalidateQueries({ queryKey: ['cover-requests'] })
    queryClient.invalidateQueries({ queryKey: ['timetable-events'] })
  }
}

/**
 * Choose who to offer a cover request to.
 *
 * The backend has ranked eligible instructors by tier since cover was built,
 * but nothing surfaced it — requests could only auto-dispatch by tier, so a
 * manager who knew who to ask had no way to say so.
 */
function ManualDispatchPanel({ request }: { request: CoverRequest }) {
  const queryClient = useQueryClient()
  const failed = useCoverActionFailed()
  const [selected, setSelected] = useState<number[]>([])

  const { data: tiers, isLoading, isError } = useQuery({
    queryKey: ['cover-candidates', request.id],
    queryFn: () => getCoverCandidates(request.id),
  })

  const { mutate: dispatch, isPending } = useMutation({
    mutationFn: () => dispatchCoverOffers(request.id, { staff_ids: selected }),
    onSuccess: ({ offers_sent }) => {
      queryClient.invalidateQueries({ queryKey: ['cover-requests'] })
      queryClient.invalidateQueries({ queryKey: ['cover-candidates', request.id] })
      queryClient.invalidateQueries({ queryKey: ['timetable-events'] })
      setSelected([])
      toast.success(
        offers_sent === 1 ? 'Offer sent' : `${offers_sent} offers sent`
      )
    },
    onError: (err) => failed(err, 'Failed to send offers'),
  })

  function toggle(staffId: number) {
    setSelected((current) =>
      current.includes(staffId)
        ? current.filter((id) => id !== staffId)
        : [...current, staffId]
    )
  }

  if (isLoading) return <p className="text-sm text-gray-400">Finding instructors…</p>
  if (isError) return <p className="text-sm text-red-500">Couldn't load instructors.</p>

  const groups = Object.entries(tiers ?? {})
    .filter(([, list]) => list.length > 0)
    .sort(([a], [b]) => Number(a) - Number(b))

  if (groups.length === 0) {
    return (
      <p className="text-sm text-gray-500">
        No eligible instructors. Cover is only offered to active instructors
        qualified to teach this class type — check their Classes tab under Staff.
      </p>
    )
  }

  return (
    <div className="space-y-4">
      {groups.map(([tier, candidates]) => (
        <div key={tier}>
          <p className="text-xs font-semibold uppercase tracking-wide text-gray-400 mb-1.5">
            {TIER_LABELS[tier] ?? `Tier ${tier}`}
          </p>
          <ul className="space-y-1">
            {(candidates as CoverCandidate[]).map((candidate) => (
              <li key={candidate.staff_id}>
                <label
                  className={`flex items-center gap-2.5 rounded-lg px-2 py-1.5 text-sm ${
                    candidate.already_offered
                      ? 'text-gray-400'
                      : 'text-gray-800 hover:bg-gray-50 cursor-pointer'
                  }`}
                >
                  <input
                    type="checkbox"
                    disabled={candidate.already_offered}
                    checked={selected.includes(candidate.staff_id)}
                    onChange={() => toggle(candidate.staff_id)}
                    className="h-4 w-4 rounded border-gray-300 text-cyan-600 focus:ring-cyan-500 disabled:opacity-50"
                  />
                  <span>{candidate.name}</span>
                  {candidate.already_offered && (
                    <span className="text-xs text-gray-400">already offered</span>
                  )}
                </label>
              </li>
            ))}
          </ul>
        </div>
      ))}

      <Button
        size="sm"
        leftIcon={<Send className="h-3.5 w-3.5" />}
        disabled={selected.length === 0}
        isLoading={isPending}
        onClick={() => dispatch()}
      >
        {selected.length === 0
          ? 'Select instructors'
          : `Send ${selected.length} offer${selected.length === 1 ? '' : 's'}`}
      </Button>
    </div>
  )
}


function classHasStarted(request: CoverRequest): boolean {
  const start = request.event_detail?.start_datetime
  return !!start && new Date(start) <= new Date()
}

function classHasFinished(request: CoverRequest): boolean {
  const end = request.event_detail?.end_datetime
  return !!end && new Date(end) <= new Date()
}

function whatDenyingDoes(request: CoverRequest): string {
  const { class_type_name: className, instructor_name: instructor } = request.event_detail
  if (request.already_covered) {
    return `${instructor ?? 'Someone'} is already covering ${className}, so the class itself won't change.`
  }
  if (!instructor) return `${className} already has no instructor. It stays that way until you assign one.`
  return `${instructor} will be taken off ${className}, and it will have no instructor until you assign one. ` +
    'They are only paid for it if you put them back on.'
}

export function CoverBoardPage() {
  const queryClient = useQueryClient()
  const failed = useCoverActionFailed()
  const [showCreateModal, setShowCreateModal] = useState(false)
  const [selectedRequest, setSelectedRequest] = useState<CoverRequest | null>(null)
  const [statusFilter, setStatusFilter] = useState('')
  const [urgencyFilter, setUrgencyFilter] = useState('')

  // Whether accepting an offer for a finished class also pays its bonus
  const [addBonus, setAddBonus] = useState(false)

  // The request being denied, while asking to confirm
  const [denying, setDenying] = useState<CoverRequest | null>(null)

  // Cancel flow state
  const [showCancelForm, setShowCancelForm] = useState(false)
  const [cancellationReason, setCancellationReason] = useState('')

  const { data: allRequests = [], isLoading, isError, refetch } = useQuery({
    queryKey: ['cover-requests', { status: statusFilter, urgency: urgencyFilter }],
    queryFn: () => listCoverRequests({ status: statusFilter || undefined, urgency: urgencyFilter || undefined }),
  })

  const { mutate: acceptOffer, isPending: isAccepting } = useMutation({
    mutationFn: ({ requestId, offerId }: { requestId: number; offerId: number }) =>
      acceptCoverOffer(requestId, offerId, addBonus),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['cover-requests'] })
      queryClient.invalidateQueries({ queryKey: ['timetable-events'] })
      toast.success('Offer accepted')
      setSelectedRequest(null)
    },
    onError: (err) => failed(err, 'Failed to accept offer'),
  })

  const { mutate: cancelRequest, isPending: isCancelling } = useMutation({
    mutationFn: ({ requestId, reason }: { requestId: number; reason: string }) =>
      cancelCoverRequest(requestId, reason),
    onSuccess: (updated) => {
      queryClient.invalidateQueries({ queryKey: ['cover-requests'] })
      queryClient.invalidateQueries({ queryKey: ['timetable-events'] })
      toast.success('Cover request cancelled')
      setSelectedRequest(updated)
      setShowCancelForm(false)
      setCancellationReason('')
    },
    onError: (err) => failed(err, 'Failed to cancel cover request'),
  })

  const { mutate: removeRequest } = useMutation({
    mutationFn: (requestId: number) => deleteCoverRequest(requestId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['cover-requests'] })
      queryClient.invalidateQueries({ queryKey: ['timetable-events'] })
      toast.success('Removed from the board')
    },
    onError: (err) => failed(err, 'Failed to remove cover request'),
  })

  const { mutate: approve } = useMutation({
    mutationFn: (requestId: number) => approveCoverRequest(requestId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['cover-requests'] })
      queryClient.invalidateQueries({ queryKey: ['timetable-events'] })
      toast.success('Cover request approved — offers sent')
    },
    onError: (err) => failed(err, 'Failed to approve cover request'),
  })

  const { mutate: deny, isPending: isDenying } = useMutation({
    mutationFn: (request: CoverRequest) => denyCoverRequest(request.id, ''),
    onSuccess: (_, request) => {
      queryClient.invalidateQueries({ queryKey: ['cover-requests'] })
      queryClient.invalidateQueries({ queryKey: ['timetable-events'] })
      toast.success(
        request.already_covered
          ? 'Cover request denied'
          : 'Cover request denied. The class has no instructor until you assign one.'
      )
    },
    onError: (err) => failed(err, 'Failed to deny cover request'),
    onSettled: () => setDenying(null),
  })

  function openDetails(request: CoverRequest) {
    setAddBonus(false)
    setSelectedRequest(request)
  }

  const pendingRequests = allRequests.filter((r) => r.status === 'pending_approval')
  const openRequests = allRequests.filter((r) => ['open', 'offered', 'critical'].includes(r.status))
  const resolvedRequests = allRequests.filter((r) => ['accepted', 'cancelled', 'expired', 'denied'].includes(r.status))

  if (isLoading) return <PageSpinner />

  // Without this, a failed request falls through to the empty state below and
  // the page cheerfully reports that every class is covered.
  if (isError) {
    return (
      <div className="p-6">
        <EmptyState
          icon={<RefreshCcw className="h-10 w-10" />}
          title="Couldn't load cover requests"
          description="Something went wrong on our end, so this list may be incomplete. Try again, and tell us if it keeps happening."
          action={{ label: 'Try again', onClick: () => refetch() }}
        />
      </div>
    )
  }

  return (
    <div>
      <PageHeader
        title="Cover Board"
        subtitle={`${openRequests.length} open request${openRequests.length !== 1 ? 's' : ''}`}
        actions={
          <RoleGuard permission="cover">
            <SetupGuard>
              <Button leftIcon={<Plus className="h-4 w-4" />} onClick={() => setShowCreateModal(true)}>
                Create Cover Request
              </Button>
            </SetupGuard>
          </RoleGuard>
        }
      />

      <UncoveredClassesPanel />

      {/* Filters */}
      <div className="flex gap-2 mb-6">
        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="rounded-lg border border-gray-300 px-3 py-1.5 text-sm bg-white text-gray-900 focus:outline-none focus:ring-2 focus:ring-cyan-500"
        >
          <option value="">All Status</option>
          <option value="pending_approval">Pending Approval</option>
          <option value="open">Open</option>
          <option value="offered">Offered</option>
          <option value="critical">Critical</option>
          <option value="accepted">Accepted</option>
          <option value="denied">Denied</option>
          <option value="cancelled">Cancelled</option>
          <option value="expired">Expired</option>
        </select>

        <select
          value={urgencyFilter}
          onChange={(e) => setUrgencyFilter(e.target.value)}
          className="rounded-lg border border-gray-300 px-3 py-1.5 text-sm bg-white text-gray-900 focus:outline-none focus:ring-2 focus:ring-cyan-500"
        >
          <option value="">All Urgency</option>
          <option value="low">Low</option>
          <option value="high">High</option>
          <option value="critical">Critical</option>
        </select>
      </div>

      <ConfirmDialog
        isOpen={!!denying}
        onClose={() => setDenying(null)}
        onConfirm={() => denying && deny(denying)}
        title="Deny this cover request?"
        message={denying ? whatDenyingDoes(denying) : ''}
        confirmLabel="Deny request"
        cancelLabel="Go back"
        isLoading={isDenying}
      />

      {/* Pending approval (manager-gated mode) */}
      {pendingRequests.length > 0 && (
        <section className="mb-8">
          <h2 className="text-sm font-semibold text-gray-700 mb-3">Pending Approval</h2>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {pendingRequests.map((request) => (
              <CoverRequestCard
                key={request.id}
                request={request}
                onViewDetails={openDetails}
                onApprove={(r) => approve(r.id)}
                onDeny={setDenying}
              />
            ))}
          </div>
        </section>
      )}

      {/* Open requests */}
      <section className="mb-8">
        <h2 className="text-sm font-semibold text-gray-700 mb-3">Open Requests</h2>
        {openRequests.length === 0 ? (
          <EmptyState
            icon={<RefreshCcw className="h-10 w-10" />}
            title="No open cover requests"
            description="There are no open requests to show."
          />
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {openRequests.map((request) => (
              <CoverRequestCard
                key={request.id}
                request={request}
                onViewDetails={openDetails}
              />
            ))}
          </div>
        )}
      </section>

      {/* Resolved requests */}
      {resolvedRequests.length > 0 && (
        <section>
          <h2 className="text-sm font-semibold text-gray-700 mb-3">Resolved &amp; Expired Requests</h2>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {resolvedRequests.map((request) => (
              <CoverRequestCard
                key={request.id}
                request={request}
                onViewDetails={openDetails}
                onRemove={(r) => {
                  if (confirm('Remove this request from the board? The record is kept for reporting.')) {
                    removeRequest(r.id)
                  }
                }}
                muted
              />
            ))}
          </div>
        </section>
      )}

      {/* Detail modal */}
      {selectedRequest && (
        <Modal
          isOpen={!!selectedRequest}
          onClose={() => {
            setSelectedRequest(null)
            setShowCancelForm(false)
            setCancellationReason('')
          }}
          title="Cover Request Details"
          size="md"
          footer={
            // Cancel footer — for still-unfilled requests
            ['open', 'offered', 'critical'].includes(selectedRequest.status) ? (
              !showCancelForm ? (
                <button
                  onClick={() => setShowCancelForm(true)}
                  className="flex items-center gap-2 text-sm text-red-500 hover:text-red-700 transition-colors font-medium"
                >
                  <XCircle className="h-4 w-4" />
                  Cancel this request
                </button>
              ) : (
                <div className="flex flex-col gap-3 w-full">
                  <div className="flex items-start gap-2">
                    <AlertTriangle className="h-4 w-4 text-amber-500 mt-0.5 shrink-0" />
                    <p className="text-sm font-medium text-gray-800">
                      Why are you cancelling this request?
                      <span className="block font-normal text-gray-500">
                        Anyone it was offered to will no longer be able to accept it.
                        {classHasStarted(selectedRequest) &&
                          " This class has started, so you'll still need to say who taught it."}
                      </span>
                    </p>
                  </div>
                  <textarea
                    value={cancellationReason}
                    onChange={(e) => setCancellationReason(e.target.value)}
                    placeholder="e.g. Class cancelled, original instructor available, venue issue..."
                    rows={3}
                    autoFocus
                    className="w-full border border-gray-200 rounded-lg px-3 py-2 text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-red-300 resize-none"
                  />
                  <div className="flex items-center gap-2 justify-end">
                    <button
                      onClick={() => {
                        setShowCancelForm(false)
                        setCancellationReason('')
                      }}
                      className="text-sm text-gray-500 hover:text-gray-700 px-3 py-1.5 rounded-lg border border-gray-200 transition-colors"
                    >
                      Go back
                    </button>
                    <button
                      onClick={() =>
                        cancelRequest({
                          requestId: selectedRequest.id,
                          reason: cancellationReason,
                        })
                      }
                      disabled={!cancellationReason.trim() || isCancelling}
                      className="flex items-center gap-1.5 text-sm font-medium text-white bg-red-500 hover:bg-red-600 px-4 py-1.5 rounded-lg disabled:opacity-50 transition-colors"
                    >
                      {isCancelling ? (
                        <span className="h-3.5 w-3.5 border-2 border-white border-t-transparent rounded-full animate-spin" />
                      ) : (
                        <XCircle className="h-3.5 w-3.5" />
                      )}
                      Confirm cancellation
                    </button>
                  </div>
                </div>
              )
            ) : undefined
          }
        >
          <div className="flex flex-col gap-4">
            {/* Offers list */}
            <div>
              <p className="text-sm font-medium text-gray-500">Offers</p>
              {classHasFinished(selectedRequest) && Number(selectedRequest.bonus_amount) > 0
                && ['offered', 'critical'].includes(selectedRequest.status) && (
                <CoverBonusOption
                  amount={selectedRequest.bonus_amount!}
                  checked={addBonus} onChange={setAddBonus} disabled={isAccepting}
                />
              )}
              {selectedRequest.offers.length === 0 ? (
                <p className="text-sm text-gray-400 mt-2">No offers yet</p>
              ) : (
                <ul className="divide-y divide-gray-100 mt-2">
                  {selectedRequest.offers.map((offer: CoverOffer) => (
                    <li key={offer.id} className="flex items-center justify-between py-2">
                      <span className="text-sm text-gray-800">{offer.instructor_name}</span>
                      <div className="flex items-center gap-2">
                        <Badge
                          variant={
                            offer.status === 'accepted'
                              ? 'green'
                              : offer.status === 'declined'
                              ? 'red'
                              : 'grey'
                          }
                        >
                          {offer.status}
                        </Badge>
                        {offer.status === 'pending' && ['offered', 'critical'].includes(selectedRequest.status) && (
                          <Button
                            size="sm"
                            leftIcon={<CheckCircle className="h-3.5 w-3.5" />}
                            onClick={() =>
                              acceptOffer({
                                requestId: selectedRequest.id,
                                offerId: offer.id,
                              })
                            }
                            isLoading={isAccepting}
                          >
                            Accept
                          </Button>
                        )}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {/* Choose who to offer it to — only while the slot is unfilled */}
            {['open', 'offered', 'critical'].includes(selectedRequest.status) && (
              <div className="border-t border-gray-100 pt-4">
                <div className="flex items-center gap-2 mb-3">
                  <Users className="h-4 w-4 text-gray-400" />
                  <p className="text-sm font-medium text-gray-500">
                    Offer to specific instructors
                  </p>
                </div>
                <ManualDispatchPanel request={selectedRequest} />
              </div>
            )}

            {/* Absence notes */}
            {selectedRequest.notes && (
              <div className="bg-gray-50 rounded-lg p-3">
                <p className="text-xs font-medium text-gray-500 mb-1">Notes</p>
                <p className="text-sm text-gray-700">{selectedRequest.notes}</p>
              </div>
            )}

            {/* Cancellation audit — shown when already cancelled */}
            {selectedRequest.status === 'cancelled' && selectedRequest.cancellation_reason && (
              <div className="bg-red-50 border border-red-100 rounded-lg p-3 flex gap-2">
                <XCircle className="h-4 w-4 text-red-400 mt-0.5 shrink-0" />
                <div>
                  <p className="text-xs font-semibold text-red-600 mb-0.5">
                    Cancelled{selectedRequest.cancelled_by_name ? ` by ${selectedRequest.cancelled_by_name}` : ''}
                  </p>
                  <p className="text-sm text-red-700">{selectedRequest.cancellation_reason}</p>
                </div>
              </div>
            )}
          </div>
        </Modal>
      )}

      <CreateCoverRequestModal
        isOpen={showCreateModal}
        onClose={() => setShowCreateModal(false)}
      />
    </div>
  )
}
