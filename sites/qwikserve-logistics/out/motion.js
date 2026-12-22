// Rails use a second, inaccessible copy to cross the seam without resetting focus.
const motion = matchMedia("(prefers-reduced-motion: reduce)");
function fallbackPortrait(img){
  const replacement=document.createElement("span");replacement.className="rider-avatar";
  replacement.setAttribute("aria-hidden","true");replacement.textContent=img.dataset.initials;img.replaceWith(replacement);
}
document.querySelectorAll("img[data-initials]").forEach(img=>{
  img.addEventListener("error",()=>fallbackPortrait(img),{once:true});
  if(img.complete && !img.naturalWidth)fallbackPortrait(img);
});
document.addEventListener("error",e=>{if(e.target.matches?.("img[data-initials]"))fallbackPortrait(e.target);},true);

document.querySelectorAll("[data-rail]").forEach(rail => {
  const frame=rail.querySelector(".rail-window"), list=rail.querySelector(".rail-group");
  const controls=rail.querySelector(".rail-controls"), toggle=rail.querySelector("[data-rail-toggle]");
  if(list.children.length < 2) return;
  const duplicate=list.cloneNode(true);
  duplicate.setAttribute("aria-hidden","true"); duplicate.inert=true;
  duplicate.querySelectorAll("img").forEach(img=>img.alt="");
  list.after(duplicate);
  let width=0, x=0, paused=false, over=false, focused=false, visible=false, id=0, last=0;
  const speed=Number(rail.dataset.speed), manual=!!rail.querySelector("[data-rail-next]");
  rail.classList.toggle("manual-rail",manual);
  function measure(){width=list.getBoundingClientRect().width; x=frame.scrollLeft; update();}
  function tick(now){
    if (!id) return;
    if(last && width){x=(x+Math.min(now-last,64)*speed/1000)%width;frame.scrollLeft=x;}
    last=now;id=requestAnimationFrame(tick);
  }
  function update(){
    controls.hidden=(motion.matches && !manual) || width<=frame.clientWidth;
    toggle.hidden=motion.matches;duplicate.hidden=controls.hidden || motion.matches;
    toggle.textContent=paused?"Play":"Pause";
    toggle.setAttribute("aria-label",paused?"Resume scrolling":"Pause scrolling");
    const run=!motion.matches && !controls.hidden && visible && !over && !focused && !paused && !document.hidden;
    frame.toggleAttribute("data-running",run);
    if(run && !id){last=0;x=frame.scrollLeft;id=requestAnimationFrame(tick);}
    if(!run && id){cancelAnimationFrame(id);id=0;}
  }
  function step(dir){
    paused=true;update();
    const nodes=[...list.children];
    const offsets=nodes.map(n=>n.getBoundingClientRect().left-list.getBoundingClientRect().left);
    const pos=frame.scrollLeft%width;
    if(motion.matches && dir>0 && frame.scrollLeft>=frame.scrollWidth-frame.clientWidth-2){frame.scrollLeft=0;return;}
    frame.scrollLeft=dir>0?(offsets.find(o=>o>pos+2)??0):([...offsets].reverse().find(o=>o<pos-2)??offsets.at(-1));
  }
  toggle.addEventListener("click",()=>{paused=!paused;update();});
  rail.querySelector("[data-rail-prev]")?.addEventListener("click",()=>step(-1));
  rail.querySelector("[data-rail-next]")?.addEventListener("click",()=>step(1));
  frame.addEventListener("pointerenter",e=>{over=e.pointerType==="mouse";update();});
  frame.addEventListener("pointerleave",()=>{over=false;update();});
  frame.addEventListener("pointerdown",()=>{paused=true;update();});
  frame.addEventListener("focusin",()=>{focused=true;update();});
  frame.addEventListener("focusout",()=>{focused=false;update();});
  document.addEventListener("visibilitychange",update);motion.addEventListener("change",measure);
  new ResizeObserver(measure).observe(frame);
  new IntersectionObserver(([entry])=>{visible=entry.isIntersecting;update();}).observe(rail);
  measure();
});

document.querySelectorAll("[data-guide]").forEach(guide=>{
  const buttons=[...guide.querySelectorAll("[data-stage]")];
  const photos=[...guide.querySelectorAll(".guide-image")];
  const prev=guide.querySelector("[data-guide-prev]"), next=guide.querySelector("[data-guide-next]");
  const small=matchMedia("(max-width:700px)");let active=-1;
  function select(index, focus=false){
    const i=Math.min(buttons.length-1,Math.max(0,index));
    if(i===active)return;
    active=i;
    guide.querySelectorAll(".journey-progress i").forEach((bar,n)=>bar.classList.toggle("filled",n<=i));
    buttons.forEach((b,n)=>{
      b.setAttribute("aria-pressed",String(n===i));b.parentNode.classList.toggle("current",n===i);
      photos[n].setAttribute("aria-hidden",String(n!==i));photos[n].classList.toggle("active",n===i);
    });
    prev.disabled=i===0;next.disabled=i===buttons.length-1;
    guide.querySelector("[data-guide-position]").textContent="Step "+(i+1)+" of "+buttons.length;
    if(focus)buttons[i].focus({preventScroll:true});
  }
  buttons.forEach((b,i)=>{
    b.addEventListener("click",()=>select(i));
    b.addEventListener("keydown",e=>{
      const target={ArrowLeft:i-1,ArrowUp:i-1,ArrowRight:i+1,ArrowDown:i+1,Home:0,End:buttons.length-1}[e.key];
      if(target!==undefined){e.preventDefault();select(target,true);}
    });
  });
  prev.addEventListener("click",()=>select(active-1));next.addEventListener("click",()=>select(active+1));
  const picture=guide.querySelector(".guide-pictures");let touch;
  picture.addEventListener("touchstart",e=>{touch=e.touches[0];},{passive:true});
  picture.addEventListener("touchend",e=>{if(!touch)return;const t=e.changedTouches[0],dx=t.clientX-touch.clientX,dy=t.clientY-touch.clientY;
    if(Math.abs(dx)>45 && Math.abs(dx)>Math.abs(dy)*1.4)select(active+(dx<0?1:-1));touch=null;},{passive:true});
  let scheduled=false;
  window.addEventListener("scroll",()=>{
    if(scheduled || small.matches || guide.contains(document.activeElement))return;
    scheduled=true;requestAnimationFrame(()=>{
      scheduled=false;
      const y=Math.max(120,window.innerHeight*.38),box=guide.getBoundingClientRect();
      if(box.top>y || box.bottom<y)return;
      const index=buttons.findLastIndex(b=>b.getBoundingClientRect().top<y);
      select(Math.max(0,index));
    });
  },{passive:true});
  select(0);guide.classList.add("enhanced");guide.querySelector(".guide-navigation").hidden=false;
});
const header=document.querySelector(".header");
const paintHeader=()=>header?.classList.toggle("is-scrolled",window.scrollY>8);
window.addEventListener("scroll",paintHeader,{passive:true});paintHeader();



// The background films start downloading as soon as the page is ready.
// Wide screens on a good connection get the sharper 1280px film; phones and
// slow or data-saving connections get the lighter 960px one. The poster is
// the film's first frame, so the film fades in over it without a jump.
const filmSource = clip => {
  const c = navigator.connection;
  const slow = c?.saveData || /(^|-)2g|3g/.test(c?.effectiveType || "");
  return window.matchMedia("(min-width: 900px)").matches && !slow && clip.dataset.loopHd ? clip.dataset.loopHd : clip.dataset.loopSrc;
};
document.querySelectorAll("video[data-loop-src]").forEach(clip => {
  const frame = clip.closest(".short-film");
  const control = frame.querySelector(".pause-film");
  const connection = navigator.connection;
  let visible = false;
  let choice = "auto";
  let failed = false;

  function updateControl() {
    const playing = !clip.paused;
    control.hidden = failed || !visible;
    control.setAttribute("aria-label", playing ? "Pause film" : "Play film");
    control.title = playing ? "Pause film" : "Play film";
    control.classList.toggle("is-playing", playing);
  }

  function updatePlayback() {
    const shouldPlay = visible && !document.hidden && !failed &&
      (choice === "play" || (choice === "auto" && !motion.matches && !connection?.saveData));
    if (!shouldPlay) {
      clip.pause();
      updateControl();
      return;
    }
    if (!clip.hasAttribute("src")) { clip.preload = "auto"; clip.src = filmSource(clip); }
    clip.play().catch(error => {
      if (error.name === "NotAllowedError") choice = "pause";
      updateControl();
    });
  }

  control.addEventListener("click", () => {
    choice = clip.paused ? "play" : "pause";
    updatePlayback();
  });
  // Reveal only once a real frame has been painted, so there is no flash.
  clip.addEventListener("playing", () => {
    const show = () => frame.classList.add("has-video");
    if (clip.requestVideoFrameCallback) clip.requestVideoFrameCallback(show); else setTimeout(show, 120);
    updateControl();
  });
  clip.addEventListener("pause", updateControl);
  clip.addEventListener("error", () => {
    failed = true;
    frame.classList.remove("has-video");
    updateControl();
  });
  motion.addEventListener("change", () => { choice = "auto"; updatePlayback(); });
  connection?.addEventListener("change", updatePlayback);
  document.addEventListener("visibilitychange", updatePlayback);
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    updateControl();
    updatePlayback();
  }, {threshold: 0.12}).observe(frame);
});

// Field slideshows: a plain crossfade, numbered tabs underneath, one
// factual line. Advances every 6.5s only while on screen; hovering, focusing
// or picking a tab holds it. Reduced motion: manual only.
document.querySelectorAll("[data-slideshow]").forEach(show => {
  const slides = [...show.querySelectorAll(".field-slide")];
  const lines = [...show.querySelectorAll(".field-line")];
  const tabs = [...show.querySelectorAll("[data-show-go]")];
  const DURATION = 6500;
  let index = 0, timer = 0, visible = false, held = false, chosen = false;
  show.style.setProperty("--show-duration", DURATION + "ms");
  // Slides after the first carry data-src until they are about to be shown.
  function hydrate(n) { const img = slides[n % slides.length].querySelector("img"); if (img.dataset.src) { if (img.dataset.srcset) img.srcset = img.dataset.srcset; img.src = img.dataset.src; delete img.dataset.src; } }
  function go(next, user = false) {
    index = (next + slides.length) % slides.length;
    if (user) chosen = true;
    slides.forEach((s, i) => { s.classList.toggle("is-active", i === index); s.setAttribute("aria-hidden", String(i !== index)); });
    lines.forEach((l, i) => { l.classList.toggle("is-active", i === index); l.setAttribute("aria-hidden", String(i !== index)); });
    tabs.forEach((t, i) => { t.setAttribute("aria-pressed", String(i === index)); });
    hydrate(index); if (visible) hydrate(index + 1);
    schedule();
  }
  function schedule() {
    clearTimeout(timer); timer = 0;
    const run = visible && !document.hidden;
    show.classList.toggle("is-playing", run);
    if (run) { show.classList.remove("tick"); void show.offsetWidth; show.classList.add("tick"); timer = setTimeout(() => go(index + 1), DURATION); }
    else show.classList.remove("tick");
  }
  tabs.forEach((t, i) => {
    t.addEventListener("click", () => go(i, true));
    t.addEventListener("keydown", e => { const d = {ArrowRight:1, ArrowDown:1, ArrowLeft:-1, ArrowUp:-1}[e.key]; if (d) { e.preventDefault(); go(index + d, true); tabs[index].focus(); } });
  });
  let touch;
  show.addEventListener("touchstart", e => { touch = e.touches[0]; }, {passive:true});
  show.addEventListener("touchend", e => { if (!touch) return; const dx = e.changedTouches[0].clientX - touch.clientX; if (Math.abs(dx) > 45) go(index + (dx < 0 ? 1 : -1), true); touch = null; }, {passive:true});
  document.addEventListener("visibilitychange", schedule);
  new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; if (visible) hydrate(index + 1); schedule(); }, {threshold:.2}).observe(show);
  go(0);
});
