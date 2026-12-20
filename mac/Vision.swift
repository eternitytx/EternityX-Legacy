// Offline stdin -> stdout helper. No URLs, filenames or image-derived diagnostics.
import Foundation
import CoreGraphics
import ImageIO
import UniformTypeIdentifiers
import zlib

enum Failure: Error { case invalid }
func require(_ valid: Bool) throws {
    if !valid { throw Failure.invalid }
}

let maxBytes = 12 * 1024 * 1024
func input() throws -> [UInt8] {
    var data = [UInt8]()
    while let part = try FileHandle.standardInput.read(upToCount: min(65536, maxBytes + 1 - data.count)),
          !part.isEmpty {
        data.append(contentsOf: part)
        try require(data.count <= maxBytes)
    }
    try require(data.count >= 32)
    return data
}

func dimensions(_ w: Int, _ h: Int) throws {
    try require(w > 0 && h > 0 && w <= 16384 && h <= 16384 && w * h <= 32_000_000)
}

// Bound scratch memory independently of the decoded raster size.
func verifyRows(_ compressed: inout [UInt8], _ strides: [Int]) throws {
    var stream = z_stream()
    try require(inflateInit_(&stream, ZLIB_VERSION, Int32(MemoryLayout<z_stream>.size)) == Z_OK)
    defer { inflateEnd(&stream) }
    var block = [UInt8](repeating:0, count:65536)
    try compressed.withUnsafeMutableBufferPointer { src in
        stream.next_in = src.baseAddress
        stream.avail_in = UInt32(src.count)
        var row = 0, offset = 0
        try block.withUnsafeMutableBufferPointer { dest in
            while true {
                stream.next_out = dest.baseAddress
                stream.avail_out = UInt32(dest.count)
                let status = inflate(&stream, Z_NO_FLUSH)
                let count = dest.count - Int(stream.avail_out)
                while offset < count {
                    try require(row < strides.count && dest[offset] <= 4)
                    offset += strides[row]
                    row += 1
                }
                offset -= count
                if status == Z_STREAM_END {
                    try require(row == strides.count && offset == 0 && stream.avail_in == 0)
                    break
                }
                try require(status == Z_OK && count > 0)
            }
        }
    }
}

// ImageIO can repair incomplete containers. Check framing and inflated scanline
// size first. Only pass rendering chunks and orientation to the decoder.
func png(_ b: [UInt8]) throws -> Data {
    func number(_ i: Int) -> Int {
        (0..<4).reduce(0) { ($0 << 8) + Int(b[i + $1]) }
    }
    try require(b.starts(with: [137,80,78,71,13,10,26,10]))
    let w = number(16), h = number(20)
    try dimensions(w, h)
    var pos = 8, result = Data(b.prefix(8)), compressed = [UInt8]()
    var strides = [Int]()
    var rows = 0, chunks = 0, ended = false, closed = false
    while pos + 12 <= b.count {
        chunks += 1
        let size = number(pos), start = pos + 8, end = start + size
        try require(chunks <= 16384 && end + 4 <= b.count)
        let type = String(decoding: b[pos+4..<start], as: UTF8.self)
        let crc = b.withUnsafeBufferPointer {
            crc32(0, $0.baseAddress!.advanced(by: pos+4), UInt32(size+4))
        }
        try require(crc == number(end) && (pos == 8) == (type == "IHDR"))
        if !compressed.isEmpty && type != "IDAT" { closed = true }
        switch type {
        case "IHDR":
            try require(size == 13 && b[26] == 0 && b[27] == 0 && b[28] <= 1)
            let depth = Int(b[24])
            guard let channels = [0:1, 2:3, 3:1, 4:2, 6:4][Int(b[25])] else { throw Failure.invalid }
            try require([1,2,4,8,16].contains(depth) && (channels == 1 || depth >= 8)
                        && (b[25] != 3 || depth <= 8))
            let passes = b[28] == 0 ? [(0,0,1,1)] :
                [(0,0,8,8),(4,0,8,8),(0,4,4,8),(2,0,4,4),(0,2,2,4),(1,0,2,2),(0,1,1,2)]
            for (x,y,dx,dy) in passes where w > x && h > y {
                let columns = (w - x + dx - 1) / dx
                let stride = 1 + (columns * depth * channels + 7) / 8
                let count = (h - y + dy - 1) / dy
                rows += stride * count
                strides.append(contentsOf:repeatElement(stride, count:count))
            }
            try require(rows <= 128 * 1024 * 1024)
        case "IDAT":
            try require(!closed)
            compressed.append(contentsOf: b[start..<end])
        case "IEND":
            try require(size == 0 && end + 4 == b.count)
            ended = true
        case "acTL", "fcTL", "fdAT": throw Failure.invalid
        case "PLTE", "tRNS", "sRGB", "gAMA", "cHRM": break
        case "eXIf": try require(size <= 65536)
        default:
            try require(b[pos+4] & 32 != 0)
            pos = end + 4
            continue
        }
        result.append(contentsOf: b[pos..<end+4])
        pos = end + 4
    }
    try require(ended && !compressed.isEmpty && rows > 0)
    try verifyRows(&compressed, strides)
    return result
}

// Verify the number of encoded blocks, including restart boundaries. ImageIO
// otherwise fills missing scanlines if a truncated scan is given a new EOI.
struct Bits {
    let bytes: [UInt8]
    var pos: Int
    var value = 0, left = 0

    mutating func take(_ n: Int) throws -> Int {
        while left < n {
            try require(pos < bytes.count)
            let next = Int(bytes[pos])
            pos += 1
            if next == 255 {
                try require(pos < bytes.count && bytes[pos] == 0)
                pos += 1
            }
            value = (value << 8) | next
            left += 8
        }
        left -= n
        return (value >> left) & ((1 << n)-1)
    }

    mutating func symbol(_ table: [Int:Int]) throws -> Int {
        var code = 1
        for _ in 1...16 {
            code = (code << 1) | (try take(1))
            if let result = table[code] { return result }
        }
        throw Failure.invalid
    }

    mutating func align() throws {
        let pad = (1 << left)-1
        try require(value & pad == pad)
        left = 0
    }
}

struct Scan {
    var tables = [Int:[Int:Int]]()
    var samples = [UInt8:(Int,Int)]()
    var width = 0, height = 0, restart = 0, maxH = 1, maxV = 1
    var progressive = false
    var seen = Set<UInt8>()
    var coefficients = [UInt8:[UInt64]]()

    mutating func header(_ b: [UInt8], _ p: Int, _ length: Int, _ marker: UInt8) throws {
        if marker == 0xdd {
            try require(length == 4)
            restart = Int(b[p+2])*256 + Int(b[p+3])
        } else if marker == 0xc4 {
            var i = p+2
            while i < p+length {
                try require(i+17 <= p+length)
                let id = Int(b[i])
                var table = [Int:Int](), code = 1, k = i+17
                for bit in 1...16 {
                    code <<= 1
                    for _ in 0..<Int(b[i+bit]) {
                        try require(k < p+length && code < (2 << bit)-1 && table.count < 256)
                        table[code] = Int(b[k])
                        k += 1
                        code += 1
                    }
                }
                tables[id] = table
                i = k
            }
        } else {
            progressive = marker == 0xc2
            height = Int(b[p+3])*256 + Int(b[p+4])
            width = Int(b[p+5])*256 + Int(b[p+6])
            try dimensions(width,height)
            let count = Int(b[p+7])
            try require((1...4).contains(count) && length == 8+3*count)
            for i in 0..<count {
                let id = b[p+8+i*3], hv = Int(b[p+9+i*3])
                let h = hv >> 4, v = hv & 15
                try require((1...4).contains(h) && (1...4).contains(v) && samples[id] == nil)
                maxH = max(maxH,h)
                maxV = max(maxV,v)
                samples[id] = (h,v)
            }
        }
    }

    mutating func validate(_ b: [UInt8], _ p: Int, _ length: Int) throws -> Int {
        let count = Int(b[p+2])
        try require(count > 0 && count <= samples.count && length == 6+2*count)
        var cols = (width+8*maxH-1)/(8*maxH), rows = (height+8*maxV-1)/(8*maxV)
        var blocks = [([Int:Int],[Int:Int])]()
        let start = Int(b[p+length-3]), end = Int(b[p+length-2]), approx = Int(b[p+length-1])
        try require(start <= end && end <= 63)
        if !progressive { try require(start == 0 && end == 63 && approx == 0) }
        for i in 0..<count {
            let id = b[p+3+2*i], pair = Int(b[p+4+2*i])
            guard let (h,v) = samples[id] else { throw Failure.invalid }
            if start == 0 && approx < 16 { try require(seen.insert(id).inserted) }
            if count == 1 {
                cols = (width*h+8*maxH-1)/(8*maxH)
                rows = (height*v+8*maxV-1)/(8*maxV)
            }
            let dc = tables[pair >> 4] ?? [:], ac = tables[16+(pair & 15)] ?? [:]
            for _ in 0..<(count == 1 ? 1 : h*v) { blocks.append((dc,ac)) }
        }
        try require(blocks.count <= 10)
        var bits = Bits(bytes:b,pos:p+length)
        var eob = 0
        // AC refinement consumes a correction bit for each coefficient
        // already present. Keep only a bit mask per block, never its values.
        let id = b[p+3], isAC = progressive && start > 0, refine = isAC && approx >= 16
        var masks = [UInt64]()
        if isAC {
            try require(count == 1 && seen.contains(id))
            masks = coefficients.removeValue(forKey:id) ?? [UInt64](repeating:0,count:cols*rows)
            try require(masks.count == cols*rows)
        } else if progressive { try require(end == 0) }
        for mcu in 0..<(cols*rows) {
            if restart > 0 && mcu > 0 && mcu%restart == 0 {
                try bits.align()
                try require(eob == 0 && bits.pos+1 < b.count && b[bits.pos] == 255 &&
                            b[bits.pos+1] == 0xd0 + UInt8((mcu/restart-1)%8))
                bits.pos += 2
            }
            for (dc,ac) in blocks {
                if start == 0 {
                    let n = approx >= 16 ? 1 : try bits.symbol(dc)
                    try require(n <= 11)
                    _ = try bits.take(n)
                }
                if end == 0 { continue }
                var k = max(1,start)
                var mask: UInt64 = isAC ? masks[mcu] : 0
                while k <= end && eob == 0 {
                    let s = try bits.symbol(ac), run = s >> 4, n = s & 15
                    if n == 0 && run < 15 {
                        try require(progressive || run == 0)
                        eob = (1 << run) + (try bits.take(run))
                        break
                    }
                    try require(n <= (refine ? 1 : 10))
                    _ = try bits.take(n)
                    var skip = run
                    while k <= end {
                        if refine && mask & (1 << k) != 0 { _ = try bits.take(1) }
                        else if skip == 0 { break }
                        else { skip -= 1 }
                        k += 1
                    }
                    try require(k <= end)
                    if n > 0 { mask |= 1 << k }
                    k += 1
                }
                if eob > 0 {
                    if refine {
                        while k <= end {
                            if mask & (1 << k) != 0 { _ = try bits.take(1) }
                            k += 1
                        }
                    }
                    eob -= 1
                }
                if isAC { masks[mcu] = mask }
            }
        }
        try bits.align()
        try require(eob == 0)
        if isAC { coefficients[id] = masks }
        return bits.pos
    }
}

// The system encoder can add synthetic EXIF and Photoshop segments even
// to a fresh sRGB bitmap. Discard APP1..APP15 and comments before export.
func cleanJPEG(_ data: NSData) throws -> Data {
    let b = [UInt8](data as Data)
    var output = Data(b.prefix(2)), i = 2
    while i+4 <= b.count && b[i] == 255 {
        let marker = b[i+1]
        if marker == 0xda {
            output.append(contentsOf:b[i...])
            return output
        }
        let end = i+2+Int(b[i+2])*256+Int(b[i+3])
        try require(end <= b.count && end >= i+4)
        if !(0xe1...0xef).contains(marker) && marker != 0xfe {
            output.append(contentsOf:b[i..<end])
        }
        i = end
    }
    throw Failure.invalid
}

func jpeg(_ b: [UInt8]) throws -> Data {
    var scan = Scan()
    var pos = 2, frame = false, scans = 0, segments = 0
    while pos + 1 < b.count {
        try require(b[pos] == 255)
        while pos < b.count && b[pos] == 255 { pos += 1 }
        try require(pos < b.count)
        let marker = b[pos]
        pos += 1
        if marker == 0xd9 {
            try require(frame && scans > 0 && pos == b.count && scan.seen.count == scan.samples.count)
            return Data(b)
        }
        segments += 1
        try require(segments <= 8192 && pos + 2 <= b.count)
        let length = Int(b[pos]) * 256 + Int(b[pos+1])
        try require(length >= 2 && pos + length <= b.count)
        switch marker {
        case 0xc0, 0xc1, 0xc2:
            try require(!frame && length >= 11 && b[pos+2] == 8)
            try scan.header(b,pos,length,marker)
            frame = true
        case 0xda:
            scans += 1
            try require(frame && scans <= 64 && length >= 8)
        case 0xe2:
            try require(!b[pos+2..<pos+length].starts(with: [77,80,70,0]))
        case 0xc4, 0xdd: try scan.header(b,pos,length,marker)
        case 0xdb, 0xe0...0xef, 0xfe: break
        default: throw Failure.invalid
        }
        pos = marker == 0xda ? try scan.validate(b,pos,length) : pos+length
    }
    throw Failure.invalid
}

func decode() throws -> (CGImage, Int, Int) {
    let bytes = try input()
    let isJPEG = bytes.starts(with: [255,216])
    let data = try isJPEG ? jpeg(bytes) : png(bytes)
    guard let src = CGImageSourceCreateWithData(data as CFData, nil),
          CGImageSourceGetType(src) as String? == (isJPEG ? UTType.jpeg : UTType.png).identifier,
          CGImageSourceGetCount(src) == 1, CGImageSourceGetStatus(src) == .statusComplete,
          let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString:Any],
          let width = props[kCGImagePropertyPixelWidth] as? Int,
          let height = props[kCGImagePropertyPixelHeight] as? Int else { throw Failure.invalid }
    try dimensions(width, height)
    let orientation = props[kCGImagePropertyOrientation] as? Int ?? 1
    try require((1...8).contains(orientation))
    let options: [CFString:Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways:true,
        kCGImageSourceCreateThumbnailWithTransform:true,
        kCGImageSourceThumbnailMaxPixelSize:min(2560, max(width,height)),
        kCGImageSourceShouldCacheImmediately:true
    ]
    guard let image = CGImageSourceCreateThumbnailAtIndex(src, 0, options as CFDictionary),
          CGImageSourceGetStatusAtIndex(src, 0) == .statusComplete else { throw Failure.invalid }
    return orientation >= 5 ? (image, height, width) : (image, width, height)
}

func render(_ image: CGImage, _ edge: Int) throws -> CGContext {
    let ratio = min(1, Double(edge) / Double(max(image.width,image.height)))
    let w = max(1, Int((Double(image.width)*ratio).rounded()))
    let h = max(1, Int((Double(image.height)*ratio).rounded()))
    guard let c = CGContext(data:nil, width:w, height:h, bitsPerComponent:8, bytesPerRow:w*4,
                            space:CGColorSpace(name:CGColorSpace.sRGB)!,
                            bitmapInfo:CGImageAlphaInfo.noneSkipLast.rawValue | CGBitmapInfo.byteOrder32Big.rawValue)
    else { throw Failure.invalid }
    let rect = CGRect(x:0,y:0,width:w,height:h)
    c.setFillColor(gray:1,alpha:1)
    c.fill(rect)
    c.interpolationQuality = .high
    c.draw(image, in:rect)
    return c
}

func preview(_ image: CGImage, _ edge: Int, _ limit: Int) throws -> String {
    guard let clean = try render(image, edge).makeImage() else { throw Failure.invalid }
    for quality in [0.86,0.70,0.52,0.32,0.15] {
        let data = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil)
        else { throw Failure.invalid }
        CGImageDestinationAddImage(dest, clean, [kCGImageDestinationLossyCompressionQuality:quality] as CFDictionary)
        if CGImageDestinationFinalize(dest) && data.length <= limit {
            return try cleanJPEG(data).base64EncodedString()
        }
    }
    throw Failure.invalid
}

// Signal descriptor v1. Fixed normalized coordinates make a resized or
// re-encoded copy comparable. No learned weights or external resources.
func features(_ image: CGImage) throws -> [Float] {
    let c = try render(image, 96)
    guard let pixels = c.data?.assumingMemoryBound(to:UInt8.self) else { throw Failure.invalid }
    let w = c.width, h = c.height
    var cells = [Float](repeating:0, count:144*3)
    var histogram = [Float](repeating:0, count:48)
    // Average an 8x8 lattice per cell. Replicate samples for very small images.
    for y in 0..<96 {
        for x in 0..<96 {
            let offset = ((y*h/96)*w + x*w/96)*4
            let i = (y/8*12 + x/8)*3
            for k in 0..<3 {
                let channel = Float(pixels[offset+k])/255
                cells[i+k] += channel/64
                let bin = channel*15
                let left = Int(bin), blend = bin - Float(left)
                histogram[k*16+left] += (1-blend)/9216
                if left < 15 { histogram[k*16+left+1] += blend/9216 }
            }
        }
    }
    var luma = [Float](repeating:0, count:144)
    var v = [Float](repeating:0, count:768)
    for i in 0..<144 {
        let r = cells[i*3], g = cells[i*3+1], b = cells[i*3+2]
        luma[i] = 0.299*r + 0.587*g + 0.114*b
        v[i*5] = luma[i] - 0.5
        v[i*5+1] = r-g
        v[i*5+2] = b-(r+g)/2
    }
    for i in 0..<144 {
        if i%12 < 11 { v[i*5+3] = 1.6*(luma[i+1] - luma[i]) }
        if i < 132 { v[i*5+4] = 1.6*(luma[i+12] - luma[i]) }
    }
    for i in 0..<48 { v[720+i] = 1.3*sqrt(histogram[i]) }
    let norm = sqrt(v.reduce(Float(0)) { $0 + $1*$1 })
    try require(norm.isFinite && norm > 0)
    return v.map { $0/norm }
}

func color(_ p: UnsafePointer<UInt8>) -> String {
    let r = Int(p[0]), g = Int(p[1]), b = Int(p[2])
    let top = max(r,g,b), d = top - min(r,g,b)
    if top < 46 { return "黑色" }
    if d < 26 { return top > 222 ? "白色" : "灰色" }
    var hue: Int
    if top == r { hue = (g-b)*60/d }
    else if top == g { hue = 120 + (b-r)*60/d }
    else { hue = 240 + (r-g)*60/d }
    if hue < 0 { hue += 360 }
    switch hue {
    case 15..<45: return top < 155 ? "棕色" : "橙色"
    case 45..<70: return "黄色"
    case 70..<166: return "绿色"
    case 166..<195: return "青色"
    case 195..<261: return "蓝色"
    case 261..<310: return "紫色"
    case 310..<345: return "粉色"
    default: return "红色"
    }
}

func spatial(_ image: CGImage) throws -> [String] {
    let c = try render(image, 120)
    guard let pixels = c.data?.assumingMemoryBound(to:UInt8.self) else { return [] }
    let w = c.width, h = c.height
    var border = [String:Int](), counts = [String:Int](), xs = [String:Int](), ys = [String:Int]()
    for y in 0..<h {
        for x in 0..<w {
            let name = color(pixels.advanced(by:(y*w+x)*4))
            counts[name,default:0] += 1
            xs[name,default:0] += x
            ys[name,default:0] += y
            if x == 0 || x == w-1 || y == 0 || y == h-1 { border[name,default:0] += 1 }
        }
    }
    var labels = [String]()
    let bg = border.keys.sorted().max { border[$0]! < border[$1]! } ?? ""
    if (border[bg] ?? 0) * 2 > border.values.reduce(0,+) { labels.append(bg+"背景") }
    for name in counts.keys.sorted().sorted(by:{ counts[$0]! > counts[$1]! }).prefix(5) {
        let n = counts[name]!
        if n*30 < w*h || labels.contains(name+"背景") { continue }
        let x = xs[name]!*100/n/w, y = ys[name]!*100/n/h
        let place = x < 36 ? "左侧" : x > 63 ? "右侧" : y < 36 ? "上方" : y > 63 ? "下方" : "中间"
        labels.append(place+name)
    }
    return labels
}

func run() throws {
    let args = Array(CommandLine.arguments.dropFirst())
    try require(args.isEmpty || args == ["--similar"])
    let (image,w,h) = try decode()
    let vector = try features(image)
    var output: [String:Any] = ["width":w,"height":h,"features":vector]
    if args.isEmpty {
        output["labels"] = (try? spatial(image)) ?? []
        output["ocr"] = ""
        output["thumbnail"] = try preview(image, 360, 100*1024)
        output["preview"] = try preview(image, 896, 600*1024)
    }
    var bytes = try JSONSerialization.data(withJSONObject:output, options:[.sortedKeys,.withoutEscapingSlashes])
    bytes.append(10)
    try FileHandle.standardOutput.write(contentsOf:bytes)
}

do { try run() } catch { exit(1) }
