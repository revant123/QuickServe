// The app's animated building blocks. Pages import from here, never from
// ../reactbits directly, so colours and defaults live in one place.
import './motion.css'

// ThinkingLoader isn't exported here on purpose: it's lazy-loaded by path, and
// a re-export would pull it (and its CSS) into the first-load bundle.

export { AnimatedNumber } from './AnimatedNumber'
export { HeroTilt } from './HeroTilt'
export { InteractiveCard } from './InteractiveCard'
export { Magnetic } from './Magnetic'
export { PALETTE } from './palette'
export { RevealWords } from './RevealWords'
export { Shimmer } from './Shimmer'
export { CardSkeletons, DishSkeletons } from './Skeletons'
export { SparkOnTap } from './SparkOnTap'
