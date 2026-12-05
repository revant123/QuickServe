import { render, screen } from '@testing-library/react'
import { RevealWords } from './RevealWords'

describe('RevealWords', () => {
  it('keeps the headline readable as one sentence', () => {
    render(
      <h2>
        <RevealWords text="Royal thalis from five regions" />
      </h2>,
    )
    expect(screen.getByRole('heading', { name: 'Royal thalis from five regions' })).toBeInTheDocument()
  })
})
