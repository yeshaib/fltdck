import AppKit

/// The fltdck mark (an artificial horizon), drawn in code so it's crisp at any size.
/// Source of truth for the artwork: brand/src/mark-template.svg.
enum BrandMark {
    /// Monochrome template image for the menu bar: macOS tints it for light/dark menu bars.
    static let menuBar: NSImage = {
        let size = NSSize(width: 18, height: 18)
        let image = NSImage(size: size, flipped: true) { rect in
            let s = rect.width / 64   // artwork is on a 64-point grid
            func p(_ x: CGFloat, _ y: CGFloat) -> NSPoint { NSPoint(x: x * s, y: y * s) }
            NSColor.black.setStroke()
            NSColor.black.setFill()

            let dial = NSBezierPath(ovalIn: NSRect(x: 6 * s, y: 6 * s, width: 52 * s, height: 52 * s))
            // ground: lower part of the dial, tilted like the icon
            NSGraphicsContext.saveGraphicsState()
            dial.addClip()
            let t = NSAffineTransform()
            t.translateX(by: 32 * s, yBy: 32 * s)
            t.rotate(byDegrees: -8)
            t.translateX(by: -32 * s, yBy: -32 * s)
            t.concat()
            NSColor.black.withAlphaComponent(0.35).setFill()
            NSRect(x: -10 * s, y: 34 * s, width: 84 * s, height: 40 * s).fill()
            NSGraphicsContext.restoreGraphicsState()

            dial.lineWidth = 5 * s
            dial.stroke()

            let wing = NSBezierPath()
            wing.move(to: p(15, 35)); wing.line(to: p(26, 35)); wing.line(to: p(32, 29))
            wing.line(to: p(38, 35)); wing.line(to: p(49, 35))
            wing.lineWidth = 5 * s
            wing.lineCapStyle = .round
            wing.lineJoinStyle = .round
            wing.stroke()
            return true
        }
        image.isTemplate = true
        image.accessibilityDescription = "fltdck"
        return image
    }()
}
