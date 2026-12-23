// Orthographic, depth-sorted canvas. Cache the filament bundles so playback only
// needs to composite the three illumination states and draw the moving signals.
function createField(canvas, pins, {topics, focusItems}, onSelect, onDirectory, onZoom) {
  const ctx = canvas.getContext('2d')
  const tau = 2 * Math.PI
  const clamp = (n, a, b) => Math.max(a, Math.min(b, n))
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  const palette = {
    hit: ['#15caaa', '#48ffda', '#dcfff7'],
    candidate: ['#6748ff', '#a78bff', '#eee5ff'],
    idle: ['#305088', '#638cc6', '#aacefe']
  }

  function random(seed) {
    return () => {
      seed = (1664525 * seed + 1013904223) >>> 0
      return seed / 4294967296
    }
  }

  function oval(c, x, y, rx, ry, color, alpha, width = 0) {
    c.save()
    c.globalAlpha *= alpha
    c.beginPath()
    c.ellipse(x, y, rx, ry, 0, 0, tau)
    if (width) {
      c.lineWidth = width
      c.strokeStyle = color
      c.stroke()
    } else {
      c.fillStyle = color
      c.fill()
    }
    c.restore()
  }

  function glow(c, x, y, rx, ry, color, alpha) {
    c.save()
    c.globalAlpha *= alpha
    c.translate(x, y)
    c.scale(rx, ry)
    const g = c.createRadialGradient(0, 0, 0, 0, 0, 1)
    g.addColorStop(0, color)
    g.addColorStop(.4, color + '65')
    g.addColorStop(1, color + '00')
    c.fillStyle = g
    c.fillRect(-1, -1, 2, 2)
    c.restore()
  }

  function bundle(kind, seed) {
    const sprite = document.createElement('canvas')
    sprite.width = 400
    sprite.height = 620
    const c = sprite.getContext('2d')
    c.scale(2, 2)
    c.translate(100, 50)
    const rand = random(337 + seed)
    const [dark, light, white] = palette[kind]
    const hot = kind !== 'idle'
    glow(c, 0, 100, 89, 160, dark, hot ? .43 : .24)
    glow(c, 0, 198, 98, 42, dark, hot ? .45 : .23)
    glow(c, 0, 4, 83, 48, light, hot ? .31 : .12)
    oval(c, 0, 198, 56, 19, light, .23, 1)
    oval(c, 0, 196, 46, 15, light, .47, 1.2)
    oval(c, 0, 196, 35, 12, dark, .28)

    // Sinuous fibers narrow at the center and fan out into dendrites at both ends.
    c.globalCompositeOperation = 'lighter'
    for (let i = 0; i < 93; i++) {
      const angle = rand() * tau, radius = Math.sqrt(rand())
      const x = Math.cos(angle) * radius * 42, z = Math.sin(angle) * radius
      const phase = rand() * tau, drift = rand() * 13 - 6.5
      const alpha = .09 + rand() ** 2 * .48
      let px = x, py = z * 14 + rand() * 5 - 2.5
      for (let step = 1; step <= 18; step++) {
        const t = step / 18, middle = Math.sin(t * Math.PI)
        const dx = Math.cos(phase + t * 7) * 4 + drift + (rand() - .5) * 5
        const nx = x * (1 - .34 * middle) + dx * middle
        const ny = 196 * t + (1 - 2*t) * z * 14 + (rand() - .5) * 6
        c.globalAlpha = alpha * (.34 + .65 * rand())
        c.strokeStyle = i % 4 ? light : white
        c.lineWidth = i % 7 ? .65 : 1.4
        c.beginPath()
        c.moveTo(px, py)
        c.lineTo(nx, ny)
        if (rand() < .13) c.lineTo(nx + rand() * 17 - 8, ny + rand() * 13)
        c.stroke()
        c.globalAlpha = 1
        if (rand() < .38) {
          const size = .4 + rand() ** 4 * 1.75
          oval(c, nx, ny, size, size, i % 3 ? light : white, .25 + rand() * .7)
          if (size > 1.5) glow(c, nx, ny, 5, 5, light, .46)
        }
        px = nx
        py = ny
      }
      if (i % 2) {
        c.globalAlpha = alpha
        c.strokeStyle = light
        c.beginPath()
        c.moveTo(px, py)
        c.quadraticCurveTo(px, py + 7, 2 * px, 201 + z * 22)
        c.stroke()
        c.globalAlpha = 1
      }
    }
    // A scattered crown of cells with a few luminous membranes.
    for (const y of [0, 196]) {
      glow(c, 0, y, 51, 17, light, y ? .24 : .43)
      oval(c, 0, y, 42, 14, light, .46, .9)
      for (let j = 0; j < 230; j++) {
        const a = rand() * tau, r = Math.sqrt(rand())
        const x = 42 * Math.cos(a) * r
        const dy = 14 * Math.sin(a) * r + (rand() - .5) * 6
        const size = .6 + rand() ** 3 * 1.4
        oval(c, x, y + dy, size, size, j % 3 ? light : white, .23 + rand() * .7)
      }
    }
    for (let i = 0; i < 110; i++) {
      const x = (rand() - .5) * 124, y = rand() * 244 - 32
      const size = rand() * 1.4 + .2
      oval(c, x, y, size, size, light, .18 + .52 * rand())
    }
    return sprite
  }

  const sprites = {}
  for (const kind of Object.keys(palette)) {
    sprites[kind] = [1, 2, 3].map(seed => bundle(kind, seed))
  }

  let width, height, pixelRatio, top, bottom, pitch, points, fieldRows, upper, network, stars
  let selection, signals, progress, playing, hover = 0, inspecting = false
  let camera = {x: 0, y: 0, k: 1}
  let target = camera, animation = 0, drag = null
  const center = () => (top + bottom) / 2
  const hierarchy = document.getElementById('hierarchy')
  let hoveredFocus = null
  const buttons = focusItems.map(item => {
    const button = document.createElement('button')
    button.textContent = item.name
    button.setAttribute('aria-label', 'L1 ' + item.name + ', show linked topics')
    button.onclick = () => onDirectory(item)
    button.onpointerenter = button.onfocus = () => {hoveredFocus = item; draw()}
    button.onpointerleave = button.onblur = () => {hoveredFocus = null; draw()}
    document.getElementById('focus-items').append(button)
    return button
  })

  // Back to front. Keep related topics below their focus item. Only the
  // light changes during playback, never the position or size of a bundle.
  const rows = [
    [ 3,  9,  6,  7, 24, 11,  4],
    [17, 12,  1,  8, 13,  5, 20,  2],
    [30, 18, 15, 19, 16, 37, 21],
    [23, 14, 26, 25, 27, 32, 34, 29],
    [31, 22, 10, 28, 36, 33, 35]
  ]

  function layout() {
    width = canvas.clientWidth
    height = canvas.clientHeight
    pixelRatio = Math.min(devicePixelRatio || 1, 2)
    canvas.width = Math.round(width * pixelRatio)
    canvas.height = Math.round(height * pixelRatio)
    top = width < 540 ? 104 : 100
    bottom = height - (width < 670 ? 86 : 69)
    pitch = Math.min(width / 8.4, (bottom - top) / 2.54)
    const rand = random(932)
    const span = Math.min(bottom - top, pitch * (width < 540 ? 8 : 5.8))
    const midY = center() - span / 2
    const head = midY + (width < 540 ? 33 : 42)
    const foot = head + span * .15
    hierarchy.style.setProperty('--l1', midY + 1 + 'px')
    hierarchy.style.setProperty('--l2', midY + span * .30 + 'px')
    upper = focusItems.map((item,i) => {
      const x = width / 2 + (i-1) * pitch * 2.32
      return {id: topics.length + 1 + i, item, x, y: foot, head, radius: pitch * .26, row: 0}
    })
    fieldRows = rows.flatMap((ids,j) => ids.map((id,i) => {
      const row = j - 2, col = i - (ids.length - 1)/2
      const depth = 1 + row * .042
      const y = midY + span * (.743 + row * .1 + col * .004)
      const h = (.145 + rand()*.028) * depth * span
      return {
        id, row, col, y, head: y-h, radius: pitch*.219*depth,
        x: width/2 + (col*depth + row*.046)*pitch
      }
    }))
    points = [...fieldRows].sort((a,b) => a.id-b.id)
    network = []
    for (const p of points) {
      for (const q of points.slice(p.id)) {
        if (Math.hypot(p.row - q.row, p.col - q.col) < 1.2) network.push([p, q])
      }
    }
    stars = Array.from({length: 850}, () => ({
      x: rand() * width, y: rand() * height, r: .25 + rand() * .9, opacity: rand() * .43
    }))
    if (inspecting && selection) focus(selection, false)
    else if (camera.k > 1) move(camera.x, camera.y, camera.k, false)
    else positionFocus()
    draw()
  }

  function floor() {
    for (const star of stars) {
      oval(ctx, star.x, star.y, star.r, star.r, '#74a6de', star.opacity)
    }
    ctx.save()
    ctx.lineWidth = .7
    for (const [a,b] of network) {
      ctx.strokeStyle = '#629fe428'
      ctx.beginPath()
      ctx.moveTo(a.x, a.y)
      ctx.lineTo(b.x, b.y)
      ctx.stroke()
      // Fine, irregular axons laid along the base plane.
      for (let i = -1; i <= 1; i += 2) {
        const offset = (1 + Math.sin(a.id * 87 + b.id)) * pitch * .11
        ctx.strokeStyle = '#638bce31'
        ctx.beginPath()
        ctx.moveTo(a.x, a.y)
        ctx.bezierCurveTo(a.x + (b.x-a.x)*.44, a.y + offset*i,
          b.x - (b.x-a.x)*.36, b.y - offset*i, b.x, b.y)
        ctx.stroke()
      }
    }
    ctx.restore()
  }

  function ring(p, color) {
    const r = p.radius * 1.57
    oval(ctx, p.x, p.y, r, r*.35, color, .9, 1.35 / camera.k)
    ctx.save()
    ctx.setLineDash([3, 5])
    oval(ctx, p.x, p.y, r+6, r*.35+3, color, .7, 1 / camera.k)
    ctx.restore()
    for (let j = 0; j < 4; j++) {
      const a = j * Math.PI / 2
      oval(ctx, p.x + r*Math.cos(a), p.y + .35*r*Math.sin(a), 2, 2, '#eaffff', .97)
    }
  }

  function drawColumn(p, s = signals[p.id]) {
    const h = p.y - p.head, x = p.x, r = p.radius
    const hot = s.kind !== 'idle'
    const color = palette[s.kind][1]
    if (hot) {
      const glowPower = s.kind === 'hit' ? .29 : .16
      glow(ctx, x, p.head + h*.48, r*2.4, h*1.1, color, glowPower * s.value)
      glow(ctx, x, p.y, r*2.6, r, color, glowPower)
    }
    const sprite = sprites[s.kind][p.id % 3]
    ctx.save()
    ctx.globalAlpha = hot ? Math.min(1, .56 + s.value * .52) : .42 + .037*p.row
    if (p.item) ctx.globalAlpha = hot ? 1 : .82
    else if (!hot && linkedTopics.has(p.id)) ctx.globalAlpha = .56
    if (p.id === hover || p.id === selection || hoveredFocus?.links.includes(p.id)) ctx.globalAlpha = Math.min(1, ctx.globalAlpha + .23)
    if (inspecting && p.id === selection) ctx.globalAlpha = 1
    ctx.drawImage(sprite, x - r*100/42, p.head - h*50/196, r*200/42, h*310/196)
    ctx.restore()
    if (hot) {
      // The wave travels up each column as its simulated match strengthens.
      const wave = (progress * 5.5 + p.id * .78) % 1
      if (playing && !reduced.matches) {
        glow(ctx, x, p.y - wave*h, r*1.2, h*.23, color, Math.sin(wave*Math.PI) * .6)
      }
      for (let i = 0; i < 13; i++) {
        const t = (wave + i * .3743) % 1
        const px = x + Math.sin(i * 234.77 + p.id + t) * r * .65
        const y = p.y - h*t
        glow(ctx, px, y, 5, 5, color, .7)
        oval(ctx, px, y, 1.35, 1.35, '#f2fffe', .95)
      }
    }
    if (p.id === selection || p.id === hover || hoveredFocus?.links.includes(p.id) ||
        (p.item && (p.item === hoveredFocus || p.item.links.includes(hover)))) {
      ring(p, hot ? color : '#c4dafa')
    }
  }

  function downlink(parent, topic) {
    const s = signals[topic.id]
    const emphasis = hoveredFocus === parent.item || hover === topic.id
    const active = s.kind !== 'idle'
    const color = active ? palette[s.kind][1] : '#98c4fc'
    const x0 = parent.x, y0 = parent.y, x1 = topic.x, y1 = topic.head
    const dy = y1 - y0
    // Vertical tangents distinguish the descending links from lateral recall arcs.
    ctx.save()
    ctx.lineCap = 'round'
    ctx.strokeStyle = color
    ctx.beginPath()
    ctx.moveTo(x0, y0)
    ctx.bezierCurveTo(x0, y0 + dy*.43, x1, y1 - dy*.43, x1, y1)
    ctx.globalAlpha = emphasis ? .26 : active ? .13 : .05
    ctx.lineWidth = 6
    ctx.stroke()
    ctx.globalAlpha = emphasis ? 1 : active ? .82 : .46
    ctx.lineWidth = (emphasis ? 2.3 : active ? 1.65 : 1.2) / Math.sqrt(camera.k)
    ctx.stroke()
    ctx.restore()
    if (active || emphasis) {
      const t = (progress * 3 + topic.id * .29) % 1
      const x = x0 + (x1 - x0) * t*t * (3-2*t)
      const y = y0 + dy * (t**3 + 3*t*(1-t) * (.43*(1-t) + .57*t))
      glow(ctx, x, y, 10, 10, color, .87)
      oval(ctx, x, y, 2.2, 2.2, '#f4ffff', 1)
    }
    const arrow = Math.min(4.5, dy*.085)
    const end = y1 - (topic.y-topic.head)*.08 - 3
    ctx.save()
    ctx.strokeStyle = color
    ctx.lineWidth = emphasis ? 2 : 1.5
    ctx.globalAlpha = active || emphasis ? 1 : .78
    ctx.beginPath()
    ctx.moveTo(x1-arrow, end-arrow)
    ctx.lineTo(x1, end)
    ctx.lineTo(x1+arrow, end-arrow)
    ctx.stroke()
    ctx.restore()
  }

  // Keep HTML hit targets aligned with their canvas columns under manual zoom.
  const linkedTopics = new Set(focusItems.flatMap(item => item.links))
  function positionFocus() {
    hierarchy.hidden = inspecting && camera.k > 1.03
    if (hierarchy.hidden) return
    const k = camera.k
    const screenY = y => (y - center() - camera.y)*k + center()
    const nameTop = Math.max(top-9, screenY(upper[0].head) - (width < 540 ? 32 : 41))
    const foot = screenY(upper[0].y)
    upper.forEach((p,i) => {
      const x = width/2 + (p.x - width/2 - camera.x)*k
      const button = buttons[i]
      button.hidden = foot < top + 16 || nameTop >= bottom || x < 0 || x > width
      button.style.left = x + 'px'
      button.style.top = nameTop + 'px'
      button.style.height = (Math.max(0, foot - nameTop) + 10) + 'px'
      button.style.minWidth = p.radius*2*k + 'px'
    })
  }

  function drawFocus() {
    upper.forEach((p,i) => {
      const linked = p.item.links.map(id => points[id-1])
      const strongest = linked.map(topic => signals[topic.id])
        .reduce((a,b) => a.value >= b.value ? a : b)
      buttons[i].classList.toggle('active', strongest.kind === 'hit')
      for (const topic of linked) downlink(p, topic)
      drawColumn(p, strongest)
    })
  }

  function connect(a, b, primary) {
    const color = palette[primary ? 'hit' : 'candidate'][1]
    const ax = a.x, ay = a.head, bx = b.x, by = b.head
    const lift = Math.min(Math.hypot(bx-ax, by-ay)*.33, pitch*.74, (bottom-top)*.12)
    const x1 = ax + (bx-ax)*.24, y1 = ay - lift
    const x2 = bx - (bx-ax)*.22, y2 = by - lift
    const t = (progress * 3 + b.id * .472) % 1
    const cubic = (a, b, c, d) => (1-t)**3*a + 3*(1-t)**2*t*b + 3*(1-t)*t*t*c + t**3*d
    ctx.save()
    ctx.strokeStyle = color
    ctx.lineCap = 'round'
    for (const [offset, stroke, alpha] of [[0,7,.045],[0,2.8,.1],[-9,.6,.25],[7,.65,.32],[0,1,.78]]) {
      ctx.lineWidth = stroke
      ctx.globalAlpha = alpha * (primary ? 1 : .61)
      ctx.beginPath()
      ctx.moveTo(ax + offset, ay)
      ctx.bezierCurveTo(x1 + offset*2, y1 + offset, x2 - offset, y2 + offset*2, bx - offset, by)
      ctx.stroke()
    }
    ctx.restore()
    const x = cubic(ax, x1, x2, bx), y = cubic(ay, y1, y2, by)
    glow(ctx, x, y, 10, 10, color, .66)
    oval(ctx, x, y, primary ? 2 : 1.4, primary ? 2 : 1.4, '#f4ffff', .95)
  }

  function routes() {
    const active = points.filter(p => signals[p.id].kind !== 'idle')
    const recalled = active.filter(p => signals[p.id].kind === 'hit')
    const root = active.find(p => signals[p.id].rank === 1)
    if (!root) return
    for (const p of active) {
      if (p === root) continue
      const main = signals[p.id].kind === 'hit'
      const distance = q => Math.hypot(q.x-p.x, q.head-p.head)
      const from = main || !recalled.length ? root :
        recalled.reduce((a,b) => distance(a) < distance(b) ? a : b)
      connect(from, p, main)
    }
  }

  function label(p) {
    // Draw labels in screen space to preserve type size while zooming.
    const name = topics[p.id - 1].name
    const compact = width < 640 && camera.k < 1.1 && !hover
    const below = p.id === selection && camera.k <= 1.03 && p.row <= 0
    const s = signals[p.id]
    const color = s.kind === 'idle' ? '#aecbf3' : palette[s.kind][1]
    const x = (p.x - camera.x - width/2) * camera.k + width/2
    const y = ((below ? p.y : p.head) - camera.y - center()) * camera.k + center()
    if (x < 0 || x > width || y > height || y < 0) return
    const code = 'C' + String(p.id).padStart(2,'0')
    ctx.save()
    ctx.font = '500 13px "Segoe UI", system-ui, sans-serif'
    const w = compact ? 40 : Math.ceil(ctx.measureText(name).width) + 62
    const h = compact ? 22 : 30
    const left = clamp(x - w/2, 10, width - 10 - w)
    const y0 = y + p.radius * camera.k * (below ? .56 : -.35)
    const base = below ? y0 + (compact ? 6 : 12) : Math.max(top + h, y0 - 23)
    const yBox = below ? base : base-h
    ctx.strokeStyle = color
    ctx.globalAlpha = .8
    if (below || base < y0 - 5) {
      ctx.beginPath()
      ctx.moveTo(x, base)
      ctx.lineTo(x, y0)
      ctx.stroke()
      oval(ctx, x, y0, 2.6, 2.6, color, 1)
    }
    ctx.beginPath()
    ctx.roundRect(left, yBox, w, h, 7)
    ctx.lineWidth = 1
    ctx.globalAlpha = .97
    ctx.fillStyle = '#0d1826'
    ctx.fill()
    ctx.globalAlpha = .55
    ctx.stroke()
    ctx.globalAlpha = 1
    ctx.textBaseline = 'middle'
    if (!compact) {
      ctx.fillStyle = '#eff6ff'
      ctx.fillText(name, left + 50, yBox + h/2)
      ctx.fillStyle = '#3a4c60'
      ctx.fillRect(left + 40, yBox + 8, 1, 14)
    }
    ctx.fillStyle = color
    ctx.font = 'bold 12px Consolas, monospace'
    ctx.fillText(code, left + (compact ? 9 : 11), yBox + h/2)
    ctx.restore()
  }

  function showLayers(p, strength) {
    const r = p.radius * camera.k
    const x = (p.x - camera.x - width/2) * camera.k + width/2
    const mid = ((p.y+p.head)/2 - camera.y - center()) * camera.k + center()
    const pinHeight = Math.max(134, (p.y-p.head) * camera.k * .8 + 34)
    const lead = width < 670 ? 22 : 48
    const left = x + r * .85 + lead
    pins.hidden = strength < .92 || left + (width < 670 ? 72 : 154) > width ||
      mid - pinHeight/2 < top || mid + pinHeight/2 > bottom + 6
    if (pins.hidden) return
    pins.style.left = left + 'px'
    pins.style.top = (mid - pinHeight/2) + 'px'
    pins.style.height = pinHeight + 'px'
    pins.style.setProperty('--lead', lead + 'px')
    pins.style.setProperty('--pin', signals[p.id].kind === 'idle' ? '#b0cdf7' : palette[signals[p.id].kind][1])
  }

  function draw() {
    if (!signals || !width || !height) return
    ctx.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0)
    ctx.clearRect(0, 0, width, height)
    ctx.save()
    ctx.translate(width/2, center())
    ctx.scale(camera.k, camera.k)
    ctx.translate(-width/2 - camera.x, -center() - camera.y)
    const selected = points[selection-1]
    const strength = inspecting ? clamp((camera.k-1)/.55, 0, 1) : 0
    floor()
    drawFocus()
    for (const p of fieldRows) {
      if (p !== selected || !strength) drawColumn(p)
    }
    routes()
    if (strength) {
      ctx.fillStyle = 'rgba(5,11,21,' + (.81*strength) + ')'
      ctx.fillRect(-width, -height, width*3, height*3)
      drawColumn(selected)
    }
    ctx.restore()
    showLayers(selected, strength)
    // Allow the query and zoom controls to remain legible during free pan.
    const fade = ctx.createLinearGradient(0, 0, 0, height)
    fade.addColorStop(0, '#070c15ff')
    fade.addColorStop((top-18)/height, '#070c15df')
    fade.addColorStop((top+45)/height, '#070c1500')
    fade.addColorStop((bottom-4)/height, '#070c1500')
    fade.addColorStop(1, '#070c15fa')
    ctx.fillStyle = fade
    ctx.fillRect(0, 0, width, height)
    if (!hoveredFocus || hierarchy.hidden) label(points[(hover || selection) - 1])
  }

  function move(x, y, k, animate = true) {
    cancelAnimationFrame(animation)
    k = clamp(k, 1, 4)
    if (k < 1.5) inspecting = false
    const margin = k === 1 ? 0 : 1 - 1/k + .36
    const dx = width/2 * margin, dy = (bottom-top)/2 * margin
    target = {x: clamp(x, -dx, dx), y: clamp(y, -dy, dy), k}
    canvas.classList.toggle('zoomed', k > 1)
    onZoom(k)
    hoveredFocus = null
    hover = 0
    if (!animate || reduced.matches) {
      camera = target
      positionFocus()
      draw()
      return
    }
    const start = performance.now(), from = camera
    function frame(now) {
      const f = 1 - (1 - clamp((now - start)/410, 0, 1))**3
      const interpolate = key => from[key] + f*(target[key] - from[key])
      camera = {x: interpolate('x'), y: interpolate('y'), k: interpolate('k')}
      positionFocus()
      draw()
      if (f < 1) animation = requestAnimationFrame(frame)
    }
    animation = requestAnimationFrame(frame)
  }

  function focus(id, animate = true) {
    const p = points[id-1]
    inspecting = true
    const k = clamp((bottom-top) * .57 / (p.y-p.head), 1.65, 3.2)
    move(p.x - width/2, (p.y+p.head)/2 - center() - 16/k, k, animate)
  }

  function zoom(factor, px = width/2, py = center(), animate = true) {
    if (px !== width/2 || py !== center()) inspecting = false
    const k = clamp(target.k * factor, 1, 4)
    const offset = 1/target.k - 1/k
    move(target.x + (px-width/2)*offset, target.y + (py-center())*offset, k, animate)
  }

  function pick(x, y) {
    const wx = (x - width/2)/camera.k + width/2 + camera.x
    const wy = (y - center())/camera.k + center() + camera.y
    const contains = p => Math.abs(wx - p.x) <= p.radius * 1.1 &&
      wy >= p.head - p.radius*.48 && wy <= p.y + p.radius*.48
    if (inspecting && contains(points[selection-1])) return selection
    for (let i = fieldRows.length - 1; i >= 0; i--) {
      const p = fieldRows[i]
      if (contains(p)) return p.id
    }
    return 0
  }

  canvas.addEventListener('wheel', e => {
    if (e.ctrlKey || e.metaKey || (matchMedia('(max-width: 960px)').matches && !e.shiftKey)) return
    e.preventDefault()
    zoom(Math.exp(-clamp(e.deltaY,-130,130)*.0024), e.offsetX, e.offsetY, false)
  }, {passive: false})
  canvas.addEventListener('pointerdown', e => {
    if (e.button !== 0 || drag) return
    if (canvas.clientWidth !== width || canvas.clientHeight !== height) layout()
    canvas.setPointerCapture(e.pointerId)
    drag = {id: e.pointerId, x: e.offsetX, y: e.offsetY, camera, moved: false}
  })
  canvas.addEventListener('pointermove', e => {
    if (drag) {
      if (drag.id !== e.pointerId) return
      const dx = e.offsetX - drag.x, dy = e.offsetY - drag.y
      if (Math.hypot(dx,dy) > 5) drag.moved = true
      if (drag.moved) {
        const {x, y, k} = drag.camera
        inspecting = false
        canvas.style.cursor = 'grabbing'
        move(x-dx/k, y-dy/k, k, false)
      }
      return
    }
    const id = pick(e.offsetX, e.offsetY)
    canvas.style.cursor = id ? 'pointer' : ''
    if (hover !== id) { hover = id; draw() }
  })
  canvas.addEventListener('pointerup', e => {
    if (!drag || e.pointerId !== drag.id) return
    const id = !drag.moved && pick(e.offsetX, e.offsetY)
    drag = null
    canvas.style.cursor = id ? 'pointer' : ''
    if (id) onSelect(id)
  })
  canvas.addEventListener('lostpointercapture', () => {drag = null})
  canvas.addEventListener('pointerleave', () => {
    if (!drag && hover) { hover = 0; draw() }
  })
  new ResizeObserver(layout).observe(canvas)
  layout()
  return {
    render(id, states, t, isPlaying) {
      selection = id
      signals = states
      progress = t
      playing = isPlaying
      draw()
    },
    focus, zoom, fit: () => move(0, 0, 1)
  }
}
