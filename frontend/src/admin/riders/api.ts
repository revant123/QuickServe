import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap, type Schemas } from '../../api/client'

export type Rider = Schemas['RiderRow']
export type RiderDetail = Schemas['RiderDetail']
export type Availability = Schemas['Availability']
export type Verification = Schemas['VerificationStatus']
export type DirectorySort = Schemas['DirectorySort']
export type StatusAction = Schemas['StatusAction']
export type OnboardIn = Schemas['OnboardIn']

export interface DirectoryQuery {
  q: string
  availability: Availability | null
  verification: Verification | null
  demoFleet: boolean | null
  sort: DirectorySort
  descending: boolean
  page: number
  pageSize: number
}

export function useRiderSummary() {
  return useQuery({
    queryKey: ['admin', 'riders', 'summary'],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/admin/riders/summary', { signal })),
    refetchInterval: 15_000, // availability changes as riders go online and take trips
  })
}

export function useRiderDirectory(d: DirectoryQuery) {
  return useQuery({
    queryKey: ['admin', 'riders', 'list', d],
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/v1/admin/riders', {
          params: {
            query: {
              q: d.q || undefined,
              availability: d.availability ? [d.availability] : undefined,
              verification: d.verification ?? undefined,
              demo_fleet: d.demoFleet ?? undefined,
              sort: d.sort,
              descending: d.descending,
              page: d.page,
              page_size: d.pageSize,
            },
          },
          signal,
        }),
      ),
    placeholderData: keepPreviousData,
    refetchInterval: 15_000,
  })
}

export function useRider(userId: string) {
  return useQuery({
    queryKey: ['admin', 'riders', 'one', userId],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/admin/riders/{user_id}', { params: { path: { user_id: userId } }, signal })),
  })
}

/** After any change, everything about riders may be different: refetch it all. */
function useRefresh() {
  const queryClient = useQueryClient()
  return () => queryClient.invalidateQueries({ queryKey: ['admin'] })
}

export function useOnboard() {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: async (body: OnboardIn) => unwrap(await api.POST('/api/v1/admin/riders/onboard', { body })),
    onSuccess: refresh,
  })
}

export function useStatusChange(userId: string) {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: async (body: { action: StatusAction; reason: string }) =>
      unwrap(await api.POST('/api/v1/admin/riders/{user_id}/status', { params: { path: { user_id: userId } }, body })),
    onSuccess: refresh,
  })
}

export function useVerificationDecision(userId: string) {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: async (body: { approve: boolean; reason: string | null }) =>
      unwrap(await api.POST('/api/v1/admin/riders/{user_id}/verification', { params: { path: { user_id: userId } }, body })),
    onSuccess: refresh,
  })
}

export const AVAILABILITY_LABEL: Record<Availability, string> = {
  AVAILABLE: 'Available',
  ON_DELIVERY: 'On delivery',
  OFFLINE: 'Offline',
  PENDING: 'Pending verification',
  SUSPENDED: 'Suspended',
  DEACTIVATED: 'Deactivated',
}

export const VERIFICATION_LABEL: Record<Verification, string> = {
  NOT_SUBMITTED: 'Not submitted',
  PENDING: 'Awaiting check',
  VERIFIED: 'Verified',
  REJECTED: 'Rejected',
}

export const DOCUMENT_LABEL: Record<Schemas['DocumentType'], string> = {
  DRIVING_LICENCE: 'Driving licence',
  AADHAAR: 'Aadhaar',
  PAN: 'PAN card',
  VOTER_ID: 'Voter ID',
  PASSPORT: 'Passport',
}

export const ACTION_LABEL: Record<StatusAction, string> = {
  ACTIVATE: 'Activate',
  SUSPEND: 'Suspend',
  REACTIVATE: 'Reactivate',
  DEACTIVATE: 'Deactivate',
}

/** Which actions make sense for an account status (the server checks again). */
export function actionsFor(r: Pick<Rider, 'account_status' | 'verification_status'>): StatusAction[] {
  switch (r.account_status) {
    case 'PENDING_VERIFICATION':
      return r.verification_status === 'VERIFIED' ? ['ACTIVATE', 'DEACTIVATE'] : ['DEACTIVATE']
    case 'ACTIVE':
      return ['SUSPEND', 'DEACTIVATE']
    case 'SUSPENDED':
      return ['REACTIVATE', 'DEACTIVATE']
    case 'DEACTIVATED':
      return ['REACTIVATE']
  }
}

export function initials(name: string): string {
  const parts = name.trim().split(/\s+/)
  return ((parts[0]?.[0] ?? '') + (parts.length > 1 ? (parts[parts.length - 1]?.[0] ?? '') : '')).toUpperCase() || '?'
}

// ---------- ratings, reviews and reports (phase 2) ----------

export type AdminReview = Schemas['AdminRiderReview']
export type ReportStatus = Schemas['ReportStatus']
export type ProblemCategory = Schemas['ProblemCategory']

export function useRiderReviews(userId: string, f: { stars: number | null; reported: boolean | null; page: number }) {
  return useQuery({
    queryKey: ['admin', 'riders', 'reviews', userId, f],
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/v1/admin/riders/{user_id}/reviews', {
          params: { path: { user_id: userId }, query: { stars: f.stars ?? undefined, reported: f.reported ?? undefined, page: f.page, page_size: 10 } },
          signal,
        }),
      ),
    placeholderData: keepPreviousData,
  })
}

export function useReportQueue(statuses: ReportStatus[], page: number) {
  return useQuery({
    queryKey: ['admin', 'reports', statuses, page],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/admin/rider-reports', { params: { query: { status: statuses, page, page_size: 20 } }, signal })),
    placeholderData: keepPreviousData,
    refetchInterval: 30_000,
  })
}

/** Open + investigating, for the sidebar badge. */
export function useOpenReportCount() {
  const q = useReportQueue(['OPEN', 'INVESTIGATING'], 1)
  return q.data ? q.data.open + q.data.investigating : 0
}

export function useUpdateReport(reviewId: string) {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: async (body: { status: ReportStatus; note: string }) =>
      unwrap(await api.PATCH('/api/v1/admin/rider-reports/{review_id}', { params: { path: { review_id: reviewId } }, body })),
    onSuccess: refresh,
  })
}

export const REPORT_LABEL: Record<ReportStatus, string> = {
  OPEN: 'Open',
  INVESTIGATING: 'Investigating',
  RESOLVED: 'Resolved',
  DISMISSED: 'Dismissed',
}

export const PROBLEM_SHORT: Record<ProblemCategory, string> = {
  LATE: 'Late',
  RUDE_OR_UNSAFE: 'Rude or unsafe',
  FOOD_DAMAGED: 'Food damaged',
  WRONG_ORDER: 'Wrong order',
  NOT_DELIVERED: 'Not delivered',
  OTHER: 'Other',
}

/** Where a report can go next (the server checks again). */
export function nextReportSteps(s: ReportStatus): ReportStatus[] {
  if (s === 'OPEN') return ['INVESTIGATING', 'RESOLVED', 'DISMISSED']
  if (s === 'INVESTIGATING') return ['INVESTIGATING', 'RESOLVED', 'DISMISSED']
  return ['INVESTIGATING']
}
