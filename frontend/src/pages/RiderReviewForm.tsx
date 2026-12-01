import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { ApiError, api, unwrap, type Schemas } from '../api/client'
import { ErrorBox } from '../components/ui'

type Problem = Schemas['ProblemCategory']

export const PROBLEM_LABEL: Record<Problem, string> = {
  LATE: 'It came much later than promised',
  RUDE_OR_UNSAFE: 'The rider was rude, or rode unsafely',
  FOOD_DAMAGED: 'The food was spilled, crushed or opened',
  WRONG_ORDER: 'I got the wrong order',
  NOT_DELIVERED: 'It was marked delivered but never arrived',
  OTHER: 'Something else',
}

/** After delivery: rate the rider (separately from the food), and optionally report a problem. */
export function RiderReviewForm({ orderId, riderName }: { orderId: string; riderName: string }) {
  const queryClient = useQueryClient()
  const key = ['orders', orderId, 'rider-review']
  // 404 means "not rated yet": that's the normal case, not an error.
  const existing = useQuery({
    queryKey: key,
    queryFn: async ({ signal }) => {
      const r = await api.GET('/api/v1/orders/{order_id}/rider-review', { params: { path: { order_id: orderId } }, signal })
      if (r.response.status === 404) return null
      return unwrap(r)
    },
  })
  const [rating, setRating] = useState(0)
  const [comment, setComment] = useState('')
  const [reporting, setReporting] = useState(false)
  const [category, setCategory] = useState<Problem | ''>('')
  const [details, setDetails] = useState('')
  const rate = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST('/api/v1/orders/{order_id}/rider-review', {
          params: { path: { order_id: orderId } },
          body: { rating, comment, problem: reporting && category ? { category, details } : null },
        }),
      ),
    onSuccess: (review) => queryClient.setQueryData(key, review),
  })
  const first = riderName.split(' ')[0]
  const already = rate.error instanceof ApiError && rate.error.status === 409

  if (existing.isPending) return null
  if (existing.data || already) {
    const reported = existing.data?.problem_category
    return (
      <section className="panel">
        <div className="panel-body">
          <p className="notice">
            {reported ? `Thanks. You rated ${first}, and QuickServe will look into the problem you reported.` : `Thanks for rating ${first}!`}
          </p>
        </div>
      </section>
    )
  }

  function submit(e: FormEvent) {
    e.preventDefault()
    if (rating > 0 && (!reporting || category)) rate.mutate()
  }

  return (
    <section className="panel" aria-labelledby="rate-rider-title">
      <form className="panel-body stack" onSubmit={submit}>
        <h2 id="rate-rider-title" className="section-title">
          How was {first}, your rider?
        </h2>
        <p className="muted small">This rates the delivery, not the food.</p>
        <fieldset className="star-input">
          <legend className="visually-hidden">Rider rating</legend>
          {[1, 2, 3, 4, 5].map((n) => (
            <label key={n} className={n <= rating ? 'on' : ''}>
              <input type="radio" name="rider-rating" value={n} checked={rating === n} onChange={() => setRating(n)} />
              <span aria-hidden="true">★</span>
              <span className="visually-hidden">
                {n} star{n === 1 ? '' : 's'}
              </span>
            </label>
          ))}
        </fieldset>
        <label htmlFor="rider-comment" className="visually-hidden">
          Comment about the rider
        </label>
        <textarea id="rider-comment" rows={2} maxLength={500} value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Anything to say about the delivery? (optional)" />
        <label className="check-row small">
          <input type="checkbox" checked={reporting} onChange={(e) => setReporting(e.target.checked)} />
          Report a problem with the delivery
        </label>
        {reporting && (
          <div className="stack">
            <label htmlFor="problem" className="strong">
              What went wrong?
            </label>
            <select id="problem" value={category} onChange={(e) => setCategory(e.target.value as Problem | '')} required>
              <option value="">Choose one</option>
              {Object.entries(PROBLEM_LABEL).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
            <label htmlFor="problem-details" className="visually-hidden">
              Details
            </label>
            <textarea id="problem-details" rows={2} maxLength={500} value={details} onChange={(e) => setDetails(e.target.value)} placeholder="What happened? (optional)" />
            <p className="muted small">A person at QuickServe reads every report and hears from the rider too before deciding anything.</p>
          </div>
        )}
        {rate.isError && !already && <ErrorBox error={rate.error} />}
        <button type="submit" className="btn" disabled={rating === 0 || (reporting && !category) || rate.isPending}>
          {rate.isPending ? 'Sending…' : reporting ? 'Rate and report' : 'Rate rider'}
        </button>
      </form>
    </section>
  )
}
