import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap, type Schemas } from '../../api/client'

export type TrackedRider = Schemas['TrackedRider']
export type TrackDetail = Schemas['TrackDetail']
export type Alert = Schemas['AlertOut']
export type AlertKind = Schemas['AlertKind']
export type AlertStatus = Schemas['ReportStatus']
export type LocationSource = Schemas['LocationSource']

/** Riders on a shift or a delivery. The app reports every 15-30 s, so polling
 *  every 15 s keeps the map at most one report behind. */
export function useLiveRiders() {
  return useQuery({
    queryKey: ['admin', 'tracking', 'live'],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/admin/tracking/riders', { signal })),
    refetchInterval: 15_000,
  })
}

export function useRiderTrack(riderId: string | null) {
  return useQuery({
    queryKey: ['admin', 'tracking', 'one', riderId],
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/v1/admin/tracking/riders/{rider_id}', { params: { path: { rider_id: riderId! } }, signal })),
    enabled: riderId !== null,
    refetchInterval: 15_000,
  })
}

export function useAlerts(f: { statuses: AlertStatus[]; kind: AlertKind | null; riderId?: string; page: number }) {
  return useQuery({
    queryKey: ['admin', 'alerts', f],
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/v1/admin/rider-alerts', {
          params: { query: { status: f.statuses, kind: f.kind ?? undefined, rider_id: f.riderId, page: f.page, page_size: 20 } },
          signal,
        }),
      ),
    placeholderData: keepPreviousData,
    refetchInterval: 30_000,
  })
}

/** Open + investigating, for the sidebar badge. */
export function useOpenAlertCount() {
  const q = useAlerts({ statuses: ['OPEN', 'INVESTIGATING'], kind: null, page: 1 })
  return q.data?.open ?? 0
}

export function useUpdateAlert(alertId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (body: { status: AlertStatus; note: string }) =>
      unwrap(await api.PATCH('/api/v1/admin/rider-alerts/{alert_id}', { params: { path: { alert_id: alertId } }, body })),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['admin'] }),
  })
}

export const ALERT_LABEL: Record<AlertKind, string> = {
  ROUTE_DEVIATION: 'Off the planned route',
  LONG_STOP: 'Long stop',
  GPS_LOST: 'Location lost',
  DELAYED: 'Delivery delayed',
  COMPLETED_FAR: 'Delivered far from the door',
}

/** What could innocently explain each signal: shown beside it, so nobody reads it as proof. */
export const ALERT_CONTEXT: Record<AlertKind, string> = {
  ROUTE_DEVIATION: 'The planned route is straight lines between stops; roads, closures and one-way streets can put a rider well off it.',
  LONG_STOP: 'Traffic, a puncture, rain, a fuel stop or a hard-to-find address all look like this.',
  GPS_LOST: 'A flat battery, no signal, or the phone stopping the app in the background.',
  DELAYED: 'Often the kitchen, traffic or the customer, not the rider. Check the order timeline.',
  COMPLETED_FAR: 'GPS can be hundreds of metres out between buildings, and some customers meet the rider elsewhere.',
}

export const SOURCE_LABEL: Record<LocationSource, string> = {
  GPS: 'GPS',
  MANUAL: 'Chosen area',
  SIMULATED: 'Simulated',
}

export const ago = (seconds: number | null | undefined) =>
  seconds == null ? 'never' : seconds < 60 ? `${seconds}s ago` : seconds < 3600 ? `${Math.round(seconds / 60)} min ago` : `${Math.round(seconds / 3600)} h ago`

export const clock = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit' }) : '—'

export const when = (iso: string) => new Date(iso).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' })

export function nextAlertSteps(s: AlertStatus): AlertStatus[] {
  switch (s) {
    case 'OPEN':
      return ['INVESTIGATING', 'RESOLVED', 'DISMISSED']
    case 'INVESTIGATING':
      return ['INVESTIGATING', 'RESOLVED', 'DISMISSED']
    default:
      return ['INVESTIGATING']
  }
}
