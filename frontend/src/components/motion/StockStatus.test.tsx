import { render, screen } from '@testing-library/react'
import { LOW_STOCK, StockStatus, stockLevel } from './StockStatus'

describe('stock status', () => {
  it('matches the server: "low" at 5 or fewer left, like the customers\' "Only N left" badge', () => {
    expect(LOW_STOCK).toBe(5)
    expect([0, 1, 5, 6, 40].map(stockLevel)).toEqual(['out', 'low', 'low', 'ok', 'ok'])
  })

  it('says it in words, not only with a colour', () => {
    render(<StockStatus available={3} />)
    expect(screen.getByText('Running low')).toBeInTheDocument()
  })
})
