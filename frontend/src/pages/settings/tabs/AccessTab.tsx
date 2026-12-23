import React, { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { Plus, Edit2, KeyRound, RotateCcw, Trash2 } from 'lucide-react'
import {
  listUsersPage,
  inviteUser,
  updateUser,
  deactivateUser,
  reactivateUser,
  removeUserFromGym,
  sendUserPasswordReset,
} from '../../../api/settings'
import { useAuth } from '../../../hooks/useAuth'
import type { User } from '../../../types'
import { Button } from '../../../components/ui/Button'
import { Badge } from '../../../components/ui/Badge'
import { ConfirmDialog } from '../../../components/ui/ConfirmDialog'
import { Modal } from '../../../components/ui/Modal'
import { Input } from '../../../components/ui/Input'
import { Select } from '../../../components/ui/Select'
import { Pagination } from '../../../components/ui/Pagination'
import { Table } from '../../../components/ui/Table'
import { PageSpinner } from '../../../components/ui/Spinner'

const ROLE_OPTIONS = [
  { value: 'instructor',        label: 'Instructor' },
  { value: 'team_leader',       label: 'Team Leader' },
  { value: 'gym_manager',       label: 'Gym Manager' },
  { value: 'payroll',           label: 'Payroll' },
  { value: 'admin',             label: 'Admin' },
  { value: 'class_count_admin', label: 'Class Count Admin' },
]

const ROLE_LABELS: Record<string, string> = {
  owner: 'Owner', admin: 'Admin', gym_manager: 'Gym Manager',
  payroll: 'Payroll', team_leader: 'Team Leader',
  instructor: 'Instructor', class_count_admin: 'Class Count Admin',
}

/** What the server said was wrong. It arrives as { detail: { <field>: [message] } }. */
function reasonFor(err: unknown): string | undefined {
  const response = (err as { response?: { status?: number; data?: { detail?: unknown } } })?.response
  // A crash says nothing useful. 502 is ours: an email that couldn't be sent.
  if ((response?.status ?? 0) >= 500 && response?.status !== 502) return undefined
  const detail = response?.data?.detail
  const first = typeof detail === 'string' ? detail : Object.values((detail ?? {}) as Record<string, unknown>).flat()[0]
  return typeof first === 'string' ? first : undefined
}

// Longer than usual: these say what to do instead.
function showFailure(what: string, err: unknown) {
  const reason = reasonFor(err)
  toast.error(reason ? `${what}: ${reason}` : what, { duration: 8000 })
}

const iconButton =
  'inline-flex h-11 w-11 items-center justify-center rounded-lg text-gray-400 transition-colors'

export function AccessTab() {
  const queryClient = useQueryClient()
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ['users'] })
    // The Staff page shows roles and who is still to accept.
    queryClient.invalidateQueries({ queryKey: ['staff'] })
  }
  const [showInvite, setShowInvite] = useState(false)
  const [editUser, setEditUser] = useState<User | null>(null)
  const [removing, setRemoving] = useState<User | null>(null)
  const { user: me } = useAuth()

  const [inviteEmail, setInviteEmail] = useState('')
  const [inviteFirst, setInviteFirst] = useState('')
  const [inviteLast, setInviteLast] = useState('')
  const [inviteRole, setInviteRole] = useState('instructor')
  const [editRole, setEditRole] = useState('instructor')

  const [page, setPage] = useState(1)
  const PAGE_SIZE = 20

  const { data: usersPage, isLoading } = useQuery({
    queryKey: ['users', { page }],
    queryFn: () => listUsersPage({ page, page_size: PAGE_SIZE }),
  })
  const users = usersPage?.results ?? []
  const totalPages = Math.ceil((usersPage?.count ?? 0) / PAGE_SIZE)

  const { mutate: invite, isPending: isInviting } = useMutation({
    mutationFn: () =>
      inviteUser({
        email: inviteEmail,
        first_name: inviteFirst,
        last_name: inviteLast,
        role: inviteRole,
      }),
    onSuccess: ({ invite_sent, restored, must_accept }) => {
      refresh()
      if (restored && invite_sent !== false) {
        toast.success(`${inviteEmail} is back in this gym${invite_sent ? '. Invite sent again.' : ''}`)
      } else if (invite_sent && must_accept) {
        toast.success(`${inviteEmail} already has a login, so they'll get an email to accept first.`, { duration: 8000 })
      } else if (invite_sent) toast.success(`Invite sent to ${inviteEmail}`)
      else {
        toast.error("User added, but the invite email couldn't be sent. Use the send button beside their name to try again.", {
          duration: 8000,
        })
      }
      setShowInvite(false)
      setInviteEmail('')
      setInviteFirst('')
      setInviteLast('')
    },
    onError: (err) => showFailure('Failed to add user', err),
  })

  const { mutate: changeRole, isPending: isUpdating } = useMutation({
    mutationFn: () => updateUser(editUser!.id, { role: editRole as never }),
    onSuccess: () => {
      refresh()
      toast.success('Role updated')
      setEditUser(null)
    },
    onError: (err) => showFailure('Failed to update role', err),
  })

  const { mutate: deactivate } = useMutation({
    mutationFn: (id: number) => deactivateUser(id),
    onSuccess: () => {
      refresh()
      toast.success('User deactivated')
    },
    onError: (err) => showFailure('Failed to deactivate user', err),
  })

  const { mutate: reactivate } = useMutation({
    mutationFn: (id: number) => reactivateUser(id),
    onSuccess: () => {
      refresh()
      toast.success('User reactivated')
    },
    onError: (err) => showFailure('Failed to reactivate user', err),
  })

  const { mutate: removeFromGym, isPending: isRemoving } = useMutation({
    mutationFn: (id: number) => removeUserFromGym(id),
    onSuccess: () => {
      refresh()
      toast.success(removing?.invited ? 'Invite cancelled' : 'User removed from this gym')
      setRemoving(null)
    },
    onError: (err) => showFailure('Failed to remove user', err),
  })

  const { mutate: sendReset } = useMutation({
    mutationFn: (user: User) => sendUserPasswordReset(user.id),
    onSuccess: (_, user) => toast.success(user.invited ? 'Invite sent again' : 'Password reset link sent'),
    onError: (err, user) => showFailure(user.invited ? 'Failed to send invite' : 'Failed to send reset link', err),
  })

  const columns = [
    {
      key: 'name',
      header: 'Name',
      render: (user: User) => (
        <span className="font-medium text-gray-900">
          {user.invited ? '—' : `${user.first_name} ${user.last_name}`}
        </span>
      ),
    },
    {
      key: 'email',
      header: 'Email',
      render: (user: User) => <span className="text-gray-600">{user.email}</span>,
    },
    {
      key: 'role',
      header: 'Role',
      render: (user: User) => (
        <Badge variant="blue">{ROLE_LABELS[user.role] ?? user.role}</Badge>
      ),
    },
    {
      key: 'status',
      header: 'Status',
      render: (user: User) => (
        user.invited ? (
          <Badge variant="yellow" dot>Waiting to accept</Badge>
        ) : (
          <Badge variant={user.is_active ? 'green' : 'grey'} dot>
            {user.is_active ? 'Active' : 'Inactive'}
          </Badge>
        )
      ),
    },
    {
      key: 'actions',
      header: '',
      render: (user: User) => (
        <div className="flex items-center gap-1">
          <button
            onClick={() => { setEditUser(user); setEditRole(user.role) }}
            title="Change role"
            aria-label={`Change role for ${user.email}`}
            className={`${iconButton} hover:bg-cyan-50 hover:text-cyan-600`}
          >
            <Edit2 className="h-4 w-4" />
          </button>
          {(user.is_active || user.invited) && (
            <button
              onClick={() => sendReset(user)}
              title={user.invited ? 'Send invite again' : 'Send password reset link'}
              aria-label={`${user.invited ? 'Send invite again' : 'Send password reset link'} to ${user.email}`}
              className={`${iconButton} hover:bg-cyan-50 hover:text-cyan-600`}
            >
              <KeyRound className="h-4 w-4" />
            </button>
          )}
          {user.is_active && !user.invited && user.role !== 'owner' && user.id !== me?.id && (
            <button
              onClick={() => deactivate(user.id)}
              aria-label={`Deactivate ${user.email}`}
              className="min-h-[44px] px-3 text-xs text-red-500 hover:underline"
            >
              Deactivate
            </button>
          )}
          {!user.is_active && !user.invited && (
            <button
              onClick={() => reactivate(user.id)}
              title="Reactivate this user"
              aria-label={`Reactivate ${user.email}`}
              className={`${iconButton} hover:bg-cyan-50 hover:text-cyan-600`}
            >
              <RotateCcw className="h-4 w-4" />
            </button>
          )}
          {user.role !== 'owner' && user.id !== me?.id && (
            <button
              onClick={() => setRemoving(user)}
              title={user.invited ? 'Cancel invite' : 'Remove from this gym'}
              aria-label={user.invited ? `Cancel invite to ${user.email}` : `Remove ${user.email} from this gym`}
              className={`${iconButton} hover:bg-red-50 hover:text-red-600`}
            >
              <Trash2 className="h-4 w-4" />
            </button>
          )}
        </div>
      ),
    },
  ]

  if (isLoading) return <PageSpinner />

  return (
    <div>
      <div className="flex justify-end mb-4">
        <Button leftIcon={<Plus className="h-4 w-4" />} onClick={() => setShowInvite(true)}>
          Invite User
        </Button>
      </div>

      <div className="bg-white rounded-xl border border-gray-100 shadow-sm overflow-hidden">
        <>
          <Table columns={columns} data={users} keyExtractor={(u) => u.id} emptyMessage="No users found" />
          <Pagination
            page={page}
            totalPages={totalPages}
            onChange={setPage}
            totalCount={usersPage?.count}
            noun="user"
          />
        </>
      </div>

      {/* Invite modal */}
      <Modal
        isOpen={showInvite}
        onClose={() => setShowInvite(false)}
        title="Invite User"
        size="md"
        footer={
          <div className="flex justify-end gap-3">
            <Button variant="secondary" onClick={() => setShowInvite(false)}>Cancel</Button>
            <Button onClick={() => invite()} isLoading={isInviting} disabled={!inviteEmail.trim()}>Send Invite</Button>
          </div>
        }
      >
        <div className="flex flex-col gap-4">
          <div className="grid grid-cols-2 gap-3">
            <Input label="First Name" value={inviteFirst} onChange={(e) => setInviteFirst(e.target.value)} required />
            <Input label="Last Name" value={inviteLast} onChange={(e) => setInviteLast(e.target.value)} required />
          </div>
          <Input label="Email" type="email" value={inviteEmail} onChange={(e) => setInviteEmail(e.target.value)} required />
          <Select label="Role" value={inviteRole} onChange={(e) => setInviteRole(e.target.value)} options={ROLE_OPTIONS} />
          <p className="text-sm text-gray-500">We'll email them a link to choose their own password, unless they already have one.</p>
        </div>
      </Modal>

      <ConfirmDialog
        isOpen={!!removing}
        onClose={() => setRemoving(null)}
        onConfirm={() => removing && removeFromGym(removing.id)}
        title={removing?.invited ? 'Cancel this invite?' : 'Remove from this gym?'}
        message={
          removing?.invited ? `${removing.email} won't be able to join from the link they were sent, and any staff profile here is made inactive. You can invite them again.` :
          `${removing?.email} will lose access to this gym. If they don't belong to another gym, ` +
          'their login is turned off too. To undo this, invite them again.'
        }
        confirmLabel={removing?.invited ? 'Cancel invite' : 'Remove'}
        cancelLabel={removing?.invited ? 'Keep it' : 'Cancel'}
        isLoading={isRemoving}
      />

      {/* Edit role modal */}
      <Modal
        isOpen={!!editUser}
        onClose={() => setEditUser(null)}
        title="Edit User Role"
        size="sm"
        footer={
          <div className="flex justify-end gap-3">
            <Button variant="secondary" onClick={() => setEditUser(null)}>Cancel</Button>
            <Button onClick={() => changeRole()} isLoading={isUpdating}>Save</Button>
          </div>
        }
      >
        <div className="flex flex-col gap-3">
          <p className="text-sm text-gray-600">
            Updating role for <strong>{editUser?.invited ? editUser.email : `${editUser?.first_name} ${editUser?.last_name}`}</strong>
          </p>
          <Select
            label="Role"
            value={editRole}
            onChange={(e) => setEditRole(e.target.value)}
            options={ROLE_OPTIONS}
          />
        </div>
      </Modal>
    </div>
  )
}
