import { lazy, Suspense, type ReactNode } from 'react'

// Loaded after the first screen: until then the picture shows without the tilt.
const TiltedCard = lazy(() => import('../reactbits/TiltedCard'))

/**
 * A gentle 3D tilt toward the mouse, for ONE hero picture. Not for listing
 * grids. No gyroscope (it would ask phones for motion permission) and no
 * idle floating; with reduced motion it stays still.
 */
export function HeroTilt({ children, size }: { children: ReactNode; size: number }) {
  return (
    <Suspense fallback={<div style={{ width: size, height: size }}>{children}</div>}>
      <TiltedCard
        containerWidth={size}
        containerHeight={size}
        imageWidth={size}
        imageHeight={size}
        radius="50%"
        rotateAmplitude={8}
        scaleOnHover={1.03}
        glare={0.18}
        shadow={0}
        showTooltip={false}
        floating={false}
        gyroscope={false}
        intro={false}
      >
        {children}
      </TiltedCard>
    </Suspense>
  )
}
