// Draws Consilium's app icon: a gold laurel around a cyan reactor on obsidian. Writes PNGs for iconutil.
import AppKit
func draw(_ s: CGFloat) -> NSBitmapImageRep {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(s), pixelsHigh: Int(s), bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let c = NSGraphicsContext.current!.cgContext, u = s / 1024
    let body = CGRect(x: 100 * u, y: 100 * u, width: 824 * u, height: 824 * u)
    c.addPath(CGPath(roundedRect: body, cornerWidth: 185 * u, cornerHeight: 185 * u, transform: nil)); c.clip()
    let g = CGGradient(colorsSpace: nil, colors: [CGColor(red: 0.09, green: 0.13, blue: 0.17, alpha: 1), CGColor(red: 0.015, green: 0.02, blue: 0.03, alpha: 1)] as CFArray, locations: [0, 1])!
    c.drawRadialGradient(g, startCenter: CGPoint(x: 512 * u, y: 600 * u), startRadius: 0, endCenter: CGPoint(x: 512 * u, y: 512 * u), endRadius: 600 * u, options: [])
    let ctr = CGPoint(x: 512 * u, y: 520 * u)
    // laurel
    for side in [-1.0, 1.0] { for i in 0..<12 {
        let a = -Double.pi / 2 + side * (0.42 + Double(i) * 0.205), r = 300.0 * Double(u)
        let p = CGPoint(x: ctr.x + CGFloat(r * cos(a)), y: ctr.y + CGFloat(r * sin(a)))
        c.saveGState(); c.translateBy(x: p.x, y: p.y); c.rotate(by: CGFloat(a + side * 1.05))
        c.setFillColor(CGColor(red: 0.85, green: 0.71, blue: 0.42, alpha: 0.6 + 0.35 * Double(i) / 12))
        c.fillEllipse(in: CGRect(x: -44 * u, y: -15 * u, width: 88 * u, height: 30 * u)); c.restoreGState() } }
    // reactor
    c.setShadow(offset: .zero, blur: 40 * u, color: CGColor(red: 0.43, green: 0.89, blue: 1, alpha: 0.9))
    c.setStrokeColor(CGColor(red: 0.43, green: 0.89, blue: 1, alpha: 1))
    c.setLineWidth(16 * u); c.strokeEllipse(in: CGRect(x: ctr.x - 175 * u, y: ctr.y - 175 * u, width: 350 * u, height: 350 * u))
    c.setLineWidth(6 * u); c.setLineDash(phase: 0, lengths: [22 * u, 16 * u]); c.strokeEllipse(in: CGRect(x: ctr.x - 125 * u, y: ctr.y - 125 * u, width: 250 * u, height: 250 * u))
    c.setLineDash(phase: 0, lengths: [])
    c.setFillColor(CGColor(red: 0.75, green: 0.96, blue: 1, alpha: 1)); c.fillEllipse(in: CGRect(x: ctr.x - 62 * u, y: ctr.y - 62 * u, width: 124 * u, height: 124 * u))
    return rep
}
let dir = CommandLine.arguments[1]
for (n, s) in [("16x16", 16), ("16x16@2x", 32), ("32x32", 32), ("32x32@2x", 64), ("128x128", 128), ("128x128@2x", 256), ("256x256", 256), ("256x256@2x", 512), ("512x512", 512), ("512x512@2x", 1024)] {
    try! draw(CGFloat(s)).representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: "\(dir)/icon_\(n).png"))
}
