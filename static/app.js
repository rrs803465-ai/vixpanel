document.querySelectorAll('[data-copy]').forEach(b => b.onclick = () => {
  const i = b.previousElementSibling; i.select();
  if (navigator.clipboard) navigator.clipboard.writeText(i.value); else document.execCommand('copy');
  b.textContent = 'Copied';
});
document.querySelectorAll('[data-confirm]').forEach(b => b.onclick = e => {
  if (!b.dataset.ok) { e.preventDefault(); b.dataset.ok = 1; b.textContent = 'Click again to delete'; }
});
const theme = document.getElementById('theme');
if (theme) theme.onchange = () => { document.documentElement.dataset.theme = theme.value; setTimeout(() => window.paintIcons && paintIcons(), 450); }; // preview
if (document.querySelector('[data-busy]')) setTimeout(() => location.reload(), 10000);

// falling snow or twinkling stars
const c = document.getElementById('sky'), kind = c.dataset.kind;
if (['snow', 'stars'].includes(kind) && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
  const x = c.getContext('2d');
  const size = () => { c.width = innerWidth; c.height = innerHeight; };
  size(); addEventListener('resize', size);
  const dots = Array.from({length: 120}, () => ({x: Math.random(), y: Math.random(), r: Math.random() * 2 + .6, p: Math.random() * 6}));
  (function draw(t = 0) {
    x.clearRect(0, 0, c.width, c.height);
    x.fillStyle = getComputedStyle(document.documentElement).getPropertyValue('--accent');
    for (const d of dots) {
      if (kind === 'snow') d.y = (d.y + d.r / 2500) % 1;
      x.globalAlpha = kind === 'stars' ? .2 + .8 * Math.abs(Math.sin(t / 900 + d.p)) : .7;
      x.beginPath();
      x.arc(d.x * c.width + (kind === 'snow' ? Math.sin(t / 1500 + d.p) * 15 : 0), d.y * c.height, d.r, 0, 7);
      x.fill();
    }
    requestAnimationFrame(draw);
  })();
}
const wall = document.getElementById('wall'); if (wall && matchMedia('(prefers-reduced-motion: reduce)').matches) { wall.autoplay = false; wall.pause(); }
// refresh only the machine tree, so half-typed forms survive
if (document.getElementById('machine')) setInterval(async () => {
  try {
    const r = await fetch('/admin'), page = new DOMParser().parseFromString(await r.text(), 'text/html'), next = page.getElementById('machine');
    if (next) { document.getElementById('machine').innerHTML = next.innerHTML; window.paintIcons && paintIcons(); }
  } catch (e) {}
}, 10000);
