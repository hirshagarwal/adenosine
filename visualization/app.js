'use strict'

const $ = id => document.getElementById(id)
const field = createField($('field'), $('pins'), demo, selectTopic, openDirectory, scale => {
  $('scale').textContent = Math.round(scale * 100) + '%'
  $('minus-zoom').disabled = scale <= 1
  $('plus-zoom').disabled = scale >= 4
})

let run = demo.cases[0]
let selected = run.matches[0]
let progress = 1
let playing = false
let timer, previousFrame
const phases = [['Query', 0], ['Match', .32], ['Rank', .65], ['Recall', 1]]
const pad = n => String(n).padStart(2, '0')
const columnId = n => 'Column ' + pad(n)
const topicAt = id => demo.topics[id-1]

// A staged demonstration of search. These timings and strengths are fictional.
// Display weights stay separate from relevance scores in the memory library.
function signal(id, t) {
  const rank = run.matches.indexOf(id) + 1
  const other = run.candidates.indexOf(id)
  const idle = {kind: 'idle', value: 0, rank}
  if (!rank && other < 0) return idle
  const onset = rank === 1 ? .045 : .08 + ((id*13)%11) * .018
  if (t <= onset) return idle

  const ramp = (start, end) => {
    const v = Math.max(0, Math.min(1, (t-start)/(end-start)))
    return v*v*(3-2*v)
  }
  const strength = rank ? run.strengths[rank-1] : .14 + .045 * (other % 5)
  const ranked = rank && t >= .49 + rank * .031
  const pulse = (at, span) => Math.exp(-(((t-at)/span)**2))
  const noise = .044*Math.sin(t*55 + id) + .035*Math.sin(t*103)
  const warm = ramp(onset, onset+.11) * (.28 + .19*pulse(onset+.14,.043) + noise)
  const rising = ramp(.46+rank*.021, .82+rank*.022)
  const response = strength + (.13*pulse(.67+rank*.025,.035) + noise) * (1-ramp(.79,1))
  const value = Math.max(0, Math.min(1, warm*(1-rising) + response*rising))
  return {kind: ranked ? 'hit' : 'candidate', value, rank}
}

function trace() {
  const coords = []
  const samples = Math.ceil(progress*190)
  for (let i = 0; i <= samples; i++) {
    const t = Math.min(i/190, progress)
    const y = 41 - signal(selected,t).value * 35
    coords.push((300*t).toFixed(2) + ' ' + y.toFixed(2))
  }
  const path = 'M' + coords.join(' L')
  $('line').setAttribute('d', path)
  $('area').setAttribute('d', path + ' V42 H0 Z')
  $('tip').setAttribute('cx', progress*300)
  $('tip').setAttribute('cy', 41 - signal(selected,progress).value * 35)
}

function render() {
  const states = [null, ...demo.topics.map(topic => signal(topic.id, progress))]
  field.render(selected, states, progress, playing)
  for (const kind of ['hit','candidate','idle']) {
    $('count-' + kind).textContent = states.filter(s => s?.kind === kind).length
  }
  const current = states[selected]
  const status = current.kind === 'hit' ? 'Rank #' + current.rank :
                 current.kind === 'idle' ? 'Idle' : 'Candidate'
  if ($('status').textContent !== status) $('status').textContent = status
  $('status').className = current.kind
  document.querySelector('.signal').className = 'signal ' + current.kind
  $('intensity').textContent = Math.round(current.value * 100) + '%'
  trace()

  $('seek').value = Math.round(progress*1000)
  $('time').textContent = Math.round(progress * run.duration)
  $('seek').setAttribute('aria-valuetext', $('time').textContent + ' of ' + run.duration + ' milliseconds')
  $('ticks').style.setProperty('--played', (progress*100) + '%')
  phases.forEach(([, t],i) => {
    $('ticks').children[i].classList.toggle('done', progress >= t)
    $('phases').children[i].classList.toggle('current', progress >= t && progress < (phases[i+1]?.[1] ?? 2))
  })
}

function updateTopic() {
  const topic = topicAt(selected)
  $('column-id').textContent = columnId(selected)
  $('columns').value = selected
  for (const key of ['state', 'speaker', 'date']) $(key).textContent = topic[key]
  $('topic').textContent = topic.name
  $('quote').textContent = '“' + topic.quote + '”'
  $('file-name').textContent = topic.source
  render()
}

function selectTopic(id) {
  if (playing) pause()
  selected = id
  updateTopic()
  field.focus(id)
}

function cycle(direction) {
  const menu = $('columns')
  const pos = (menu.selectedIndex + direction + menu.length) % menu.length
  selectTopic(Number(menu.options[pos].value))
}

function setControls() {
  $('run').querySelector('use').setAttribute('href', playing ? '#pause' : '#bolt')
  $('run').querySelector('span').textContent = playing ? 'Pause' : 'Run recall'
  const action = playing ? 'Pause' : progress >= 1 ? 'Replay' : 'Play'
  $('toggle').setAttribute('aria-label', action + ' recall')
  $('toggle').title = action + ' recall'
  $('toggle').querySelector('use').setAttribute('href', playing ? '#pause' : progress >= 1 ? '#restart' : '#play')
}

function pause() {
  cancelAnimationFrame(timer)
  playing = false
  setControls()
}

function seek(t) {
  pause()
  progress = t
  setControls()
  render()
}

function play() {
  if (playing) {
    pause()
    render()
    return
  }
  if (progress >= 1) progress = 0
  playing = true
  setControls()
  previousFrame = performance.now()
  function advance(now) {
    const elapsed = now - previousFrame
    if (elapsed >= 32) {
      previousFrame = now
      progress = Math.min(1, progress + elapsed * Number($('rate').value) / 5400)
      if (progress === 1) pause()
      render()
    }
    if (playing) timer = requestAnimationFrame(advance)
  }
  render()
  timer = requestAnimationFrame(advance)
}

function loadCase(index, animate) {
  pause()
  run = demo.cases[index]
  progress = animate ? 0 : 1
  selected = run.matches[0]
  $('question').textContent = run.query
  $('questions').value = index
  $('duration').textContent = '/ ' + run.duration + ' ms'
  $('columns').replaceChildren()
  const ordered = [...new Set([...run.matches, ...run.candidates, ...demo.topics.map(t => t.id)])]
  for (const id of ordered) {
    $('columns').add(new Option(columnId(id) + '  ·  ' + topicAt(id).name, id))
  }
  updateTopic()
  if (animate) {
    field.fit()
    play()
  } else setControls()
}

function showDialog(title) {
  if (playing) pause()
  $('dialog-title').textContent = title
  $('content').replaceChildren()
  if (!$('details').open) $('details').showModal()
  $('details').scrollTop = 0
}

function append(parent, tag, text, className = '') {
  const node = document.createElement(tag)
  node.textContent = text
  node.className = className
  parent.append(node)
  return node
}

function openLayer(layer) {
  const topic = topicAt(selected)
  if (layer === 2 || layer === 3) {
    showDialog(topic.name)
    append($('content'), 'p', (layer === 2 ? 'L2 topic state' : 'L3 evidence') + ' · ' + topic.date, 'meta')
    const section = append($('content'), 'div', '', 'entry')
    if (layer === 3) append(section, 'strong', topic.speaker)
    append(section, 'p', layer === 2 ? topic.state : '“' + topic.quote + '”')
    const next = append($('content'), 'button', layer === 2 ? 'View L3 evidence' : 'Open L4 source', 'primary')
    next.onclick = () => openLayer(layer+1)
    return
  }
  showDialog(topic.source)
  append($('content'), 'p', 'L4 source · ' + topic.date + ' · L3 passage highlighted', 'meta')
  for (const [name, message] of topic.messages) {
    const section = append($('content'), 'div', '', 'entry')
    append(section, 'strong', name)
    const p = append(section, 'p', '')
    if (message === topic.quote) append(p, 'mark', message)
    else p.textContent = message
  }
}

$('source').onclick = () => openLayer(4)
for (const pin of $('pins').children) {
  pin.onclick = () => openLayer(Number(pin.dataset.layer))
}

$('guide').onclick = () => {
  showDialog('Exploring recall')
  $('content').append($('instructions').content.cloneNode(true))
}

$('directory').onclick = () => openDirectory()

function openDirectory(item) {
  showDialog(item ? 'L1 · ' + item.name : 'L1 topic directory')
  append($('content'), 'p', item ? item.task : demo.focus)
  append($('content'), 'p', 'Select an L2 topic to inspect its column.', 'meta')
  for (const id of item ? item.links : demo.directory) {
    const entry = append($('content'), 'button', '', 'entry')
    const name = append(entry, 'strong', '')
    append(name, 'span', 'C' + pad(id))
    name.append(topicAt(id).name)
    append(entry, 'p', topicAt(id).state)
    entry.onclick = () => {
      $('details').close()
      selectTopic(id)
    }
  }
}

$('dismiss').onclick = () => $('details').close()
$('details').onclick = event => {
  if (event.target !== $('details')) return
  const {left, right, top, bottom} = $('details').getBoundingClientRect()
  if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) $('details').close()
}
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !$('details').open) field.fit()
})
document.addEventListener('visibilitychange', () => {
  if (document.hidden && playing) pause()
})

$('focus').textContent = demo.focus
$('topic-count').textContent = demo.directory.length
demo.cases.forEach((item,i) => $('questions').add(new Option(item.query, i)))
for (const [name, t] of phases) {
  const tick = append($('ticks'), 'i', '')
  const button = append($('phases'), 'button', name)
  tick.style.left = button.style.left = (t*100) + '%'
  button.onclick = () => seek(t)
}

$('questions').onchange = e => loadCase(Number(e.target.value), true)
$('columns').onchange = e => selectTopic(Number(e.target.value))
$('next').onclick = () => cycle(1)
$('previous').onclick = () => cycle(-1)
$('reset').onclick = field.fit
$('plus-zoom').onclick = () => field.zoom(1.25)
$('minus-zoom').onclick = () => field.zoom(.8)
$('seek').oninput = e => seek(Number(e.target.value)/1000)
$('rate').onchange = e => { $('speed').textContent = e.target.value + '×' }
$('toggle').onclick = play
$('run').onclick = () => playing ? play() : loadCase($('questions').selectedIndex, true)
loadCase(0, false)
