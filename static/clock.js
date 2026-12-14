const hm = document.getElementById('clock-hm');
const sec = document.getElementById('clock-s');
const clock = document.getElementById('clock');
const fmt = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Colombo',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hourCycle: 'h23',
});
function update() {
  const parts = fmt.formatToParts(new Date());
  const h = parts.find((p) => p.type === 'hour')?.value || '--';
  const m = parts.find((p) => p.type === 'minute')?.value || '--';
  const s = parts.find((p) => p.type === 'second')?.value || '--';
  if (hm && sec) {
    hm.textContent = `${h}:${m}`;
    sec.textContent = s;
  }
  if (clock) clock.textContent = `${h}:${m}:${s}`;
}
update();
setInterval(update, 1000);

function distKm(lat1, lon1, lat2, lon2) {
  const rad = Math.PI / 180;
  const dLat = (lat2 - lat1) * rad;
  const dLon = (lon2 - lon1) * rad;
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin(dLon / 2) ** 2;
  return 6371 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

const latIn = document.getElementById('punch-lat');
const lonIn = document.getElementById('punch-lon');
const locBadge = document.getElementById('loc-status');
const locMsg = document.getElementById('loc-msg');

function updateLocBadge(lat, lon) {
  if (!locBadge) return;
  const oLat = parseFloat(locBadge.dataset.officeLat || '');
  const oLon = parseFloat(locBadge.dataset.officeLon || '');
  const oRad = parseInt(locBadge.dataset.officeRad || '200', 10);
  if (!Number.isNaN(oLat) && !Number.isNaN(oLon)) {
    const km = distKm(parseFloat(lat), parseFloat(lon), oLat, oLon);
    const onSite = km * 1000 <= oRad;
    locBadge.textContent = `${onSite ? 'On-site' : 'Off-site'} · ${km.toFixed(1)} km`;
    locBadge.className = `status ${onSite ? 'on' : 'warn-pill'}`;
  } else {
    locBadge.textContent = 'Location ready';
    locBadge.className = 'status on';
  }
}

function requestLocation(onOk, onErr) {
  if (!('geolocation' in navigator)) {
    if (locBadge) locBadge.textContent = 'Location off';
    if (onErr) onErr();
    return;
  }
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      const lat = pos.coords.latitude.toFixed(6);
      const lon = pos.coords.longitude.toFixed(6);
      if (latIn && lonIn) {
        latIn.value = lat;
        lonIn.value = lon;
      }
      if (locMsg) locMsg.hidden = true;
      updateLocBadge(lat, lon);
      if (onOk) onOk();
    },
    () => {
      if (locBadge) locBadge.textContent = 'Location off';
      if (onErr) onErr();
    },
    { enableHighAccuracy: true, timeout: 8000, maximumAge: 15000 }
  );
}

if (latIn && lonIn && locBadge) {
  requestLocation();
}

const officeBtn = document.getElementById('office-gps');
if (officeBtn && 'geolocation' in navigator) {
  officeBtn.addEventListener('click', () => {
    navigator.geolocation.getCurrentPosition((pos) => {
      const la = document.getElementById('office-lat');
      const lo = document.getElementById('office-lon');
      if (la && lo) {
        la.value = pos.coords.latitude.toFixed(6);
        lo.value = pos.coords.longitude.toFixed(6);
      }
    });
  });
}

const punchForm = document.getElementById('punch-form');
const punchBtn = document.getElementById('punch-btn');
const outModal = document.getElementById('out-modal');
if (punchForm && outModal) {
  let confirmed = false;
  punchForm.addEventListener('submit', (e) => {
    if (!confirmed) {
      e.preventDefault();
      outModal.hidden = false;
    }
  });
  document.getElementById('out-cancel')?.addEventListener('click', () => {
    outModal.hidden = true;
  });
  outModal.addEventListener('click', (e) => {
    if (e.target === outModal) outModal.hidden = true;
  });
  document.getElementById('out-confirm')?.addEventListener('click', () => {
    confirmed = true;
    const act = document.createElement('input');
    act.type = 'hidden';
    act.name = 'action';
    act.value = 'out';
    punchForm.appendChild(act);
    punchForm.submit();
  });
} else if (punchForm && punchBtn && punchBtn.value === 'in') {
  let submitting = false;
  punchForm.addEventListener('submit', (e) => {
    if (submitting) return;
    e.preventDefault();
    if (locBadge) locBadge.textContent = 'Getting location…';
    requestLocation(
      () => {
        submitting = true;
        const act = document.createElement('input');
        act.type = 'hidden';
        act.name = 'action';
        act.value = 'in';
        punchForm.appendChild(act);
        punchForm.submit();
      },
      () => {
        if (locMsg) {
          locMsg.textContent = 'Please allow location access to clock in.';
          locMsg.hidden = false;
        }
      }
    );
  });
}
