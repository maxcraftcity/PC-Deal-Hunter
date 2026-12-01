// Draws the app icon, "Pin 1": a steel chip on a graphite tile. Its pin-1 corner is cut off and filled orange,
// and its face carries one downward chevron, for a price drop.
// Usage: mkicon out.png pixels                 the Mac icon
//        mkicon out.png pixels bleed           the iPhone icon: the tile fills the square with square corners (iOS rounds them)
//        mkicon out.png width height launch    an iPhone launch screen: the Mac icon in the middle of the app's background
// Each size is drawn straight at its own pixel size: 128 px and up in full,
// 32 and 64 px simplified (two pins a side), 16 px simplified further, with shapes on whole pixels so they stay sharp.
// Apple's grid: an 824 px tile on a 1024 canvas, corner radius about 185. Everything below is in those 1024 units.
import AppKit

let args = CommandLine.arguments
let mode = args.count > 3 ? args[args.count - 1] : "mac"
let W = args.count > 2 ? Int(args[2])! : 1024, H = mode == "launch" ? Int(args[3])! : W
let px = mode == "launch" ? min(W, H) * 3 / 10 : W          // the icon's own size, which sets how much detail it gets
let bleed = mode == "bleed", scale = CGFloat(px) / (bleed ? 824 : 1024)
let full = px >= 128, tiny = px <= 16

let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: W, pixelsHigh: H, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
                           isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
let gc = NSGraphicsContext(bitmapImageRep: rep)!
NSGraphicsContext.current = gc
let cg = gc.cgContext
let srgb = CGColorSpace(name: CGColorSpace.sRGB)!
if mode == "launch" {           // the app's background (--bg), then the icon centred on it
  cg.setFillColor(CGColor(colorSpace: srgb, components: [11 / 255, 12 / 255, 14 / 255, 1])!)
  cg.fill(CGRect(x: 0, y: 0, width: W, height: H))
  cg.translateBy(x: CGFloat(W - px) / 2, y: CGFloat(H - px) / 2)
}
cg.scaleBy(x: scale, y: scale)
if bleed { cg.translateBy(x: -100, y: -100) }                // the tile's corner is the canvas corner
func col(_ h: Int, _ a: CGFloat = 1) -> CGColor {
  CGColor(colorSpace: srgb, components: [CGFloat(h >> 16 & 255) / 255, CGFloat(h >> 8 & 255) / 255, CGFloat(h & 255) / 255, a])!
}
func grad(_ cs: [CGColor]) -> CGGradient { CGGradient(colorsSpace: srgb, colors: cs as CFArray, locations: nil)! }
func P(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: x, y: y) }
func rect(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, _ r: CGFloat = 0) -> CGPath {
  CGPath(roundedRect: CGRect(x: x, y: y, width: w, height: h), cornerWidth: min(r, w / 2), cornerHeight: min(r, h / 2), transform: nil)
}
// A polygon with each corner rounded by its own radius (0 = sharp).
func poly(_ pts: [CGPoint], _ radii: [CGFloat]) -> CGMutablePath {
  let p = CGMutablePath(), n = pts.count
  p.move(to: P((pts[n - 1].x + pts[0].x) / 2, (pts[n - 1].y + pts[0].y) / 2))
  for i in 0..<n {
    if radii[i] > 0 { p.addArc(tangent1End: pts[i], tangent2End: pts[(i + 1) % n], radius: radii[i]) } else { p.addLine(to: pts[i]) }
  }
  p.closeSubpath()
  return p
}
func fill(_ p: CGPath, _ c: CGColor) { cg.addPath(p); cg.setFillColor(c); cg.fillPath() }

// ---------------------------------------------------------------- the tile: graphite, with one hairline highlight along the top
let tileRect = CGRect(x: 100, y: 100, width: 824, height: 824)
let tile = bleed ? CGPath(rect: tileRect, transform: nil) : CGPath(roundedRect: tileRect, cornerWidth: 185, cornerHeight: 185, transform: nil)
cg.saveGState()
if !bleed { cg.setShadow(offset: CGSize(width: 0, height: -8 * scale), blur: 20 * scale, color: col(0, 0.32)) }   // shadows ignore the scale
fill(tile, col(0x0E1013))
cg.restoreGState()
cg.saveGState(); cg.addPath(tile); cg.clip()
cg.drawLinearGradient(grad([col(0x1B1E23), col(0x0E1013)]), start: P(512, 924), end: P(512, 100), options: [])
if !tiny && !bleed {
  let rim = CGPath(roundedRect: tileRect.insetBy(dx: 2.5, dy: 2.5), cornerWidth: 182.5, cornerHeight: 182.5, transform: nil)
  cg.addPath(rim.copy(strokingWithWidth: 5, lineCap: .butt, lineJoin: .round, miterLimit: 10)); cg.clip()
  cg.drawLinearGradient(grad([col(0xFFFFFF, 0.16), col(0xFFFFFF, 0)]), start: P(512, 924), end: P(512, 560), options: [])
}
cg.restoreGState()

// ---------------------------------------------------------------- the chip
// body side, pin-1 cut, corner radius, pins a side, pin spacing, width and length, dark gap around the orange corner,
// chevron half-width, thickness (measured straight down) and top (0: centred)
let (s, cut, r, n, step, pw, pl, gap, ca, cv, ct): (CGFloat, CGFloat, CGFloat, Int, CGFloat, CGFloat, CGFloat, CGFloat, CGFloat, CGFloat, CGFloat) =
  full ? (464, 116, 26, 3, 92, 44, 58, 14, 130, 108, 0)
  : tiny ? (512, 128, 0, 2, 192, 64, 64, 0, 192, 128, 640)
  : (448, 128, 16, 2, 128, 64, 64, 20, 160, 128, 640)
let lo = 512 - s / 2, hi = 512 + s / 2
let steelGrad = grad([col(0xE6E8EB), col(0xB9BEC6)])
// one gradient across the whole chip, so the pins join the body without seams
func steel(_ p: CGPath, evenOdd: Bool = false) {
  cg.saveGState(); cg.addPath(p); evenOdd ? cg.clip(using: .evenOdd) : cg.clip()
  cg.drawLinearGradient(steelGrad, start: P(512, hi + pl), end: P(512, lo - pl), options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
  cg.restoreGState()
}

let soft: CGFloat = tiny ? 0 : 8                  // the slight rounding where the pin-1 cut meets the body
let face = CGMutablePath()
face.addPath(poly([P(lo, hi - cut), P(lo + cut, hi), P(hi, hi), P(hi, lo), P(lo, lo)], [soft, soft, r, r, r]))
if tiny {                       // at 16 px a slanted chevron blurs into a face, so it is drawn in whole pixels: X....X / XX..XX / .XXXX. / ..XX..
  for (x, y, w) in [(320, 576, 64), (640, 576, 64), (320, 512, 128), (576, 512, 128), (384, 448, 256), (448, 384, 128)] as [(CGFloat, CGFloat, CGFloat)] {
    face.addPath(rect(x, y, w, 64))
  }
} else {
  let top = ct > 0 ? ct : 512 + (ca + cv) / 2 - 6          // a chevron's visual middle sits a little above its geometric one
  face.addPath(poly([P(512 - ca, top), P(512, top - ca), P(512 + ca, top), P(512 + ca, top - cv), P(512, top - ca - cv), P(512 - ca, top - cv)],
                    [0, 0, 0, 0, 0, 0]))
}
steel(face, evenOdd: true)      // the chevron is a hole in the body

for k in 0..<4 {                // pins, the same on all four sides
  cg.saveGState(); cg.translateBy(x: 512, y: 512); cg.rotate(by: CGFloat(k) * .pi / 2); cg.translateBy(x: -512, y: -512)
  for i in 0..<n {
    steel(rect(512 + (CGFloat(i) - CGFloat(n - 1) / 2) * step - pw / 2, hi - 4, pw, pl + 4, tiny ? 0 : 6))
  }
  cg.restoreGState()
}

// the orange pin-1 corner, set into the cut
let leg = cut - gap * 1.414
fill(poly([P(lo, hi), P(lo, hi - leg), P(lo + leg, hi)], tiny ? [0, 0, 0] : [8, 4, 4]), col(0xFF6B1A))

try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: args[1]))
