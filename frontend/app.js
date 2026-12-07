'use strict';

const flagKey = 'ENABLE_URGENT_PREEMPT';
const flagStatus = document.querySelector('#flag-status');
const modeButtons = [...document.querySelectorAll('[data-mode]')];
const operator = document.querySelector('#operator');
const dateInput = document.querySelector('#schedule-date');
const venueList = document.querySelector('#venues');
const scheduleHeading = document.querySelector('#schedule-heading');
const scheduleStatus = document.querySelector('#schedule-status');
const agenda = document.querySelector('#agenda');
const form = document.querySelector('#booking-form');
const fields = form.elements;
const submitButton = document.querySelector('#submit-booking');
const priorityHint = document.querySelector('#priority-hint');
const feedback = document.querySelector('#booking-feedback');
const bookingMessage = document.querySelector('#booking-message');
const conflictList = document.querySelector('#conflict-list');
const suggestionBox = document.querySelector('#suggestion-box');
const suggestions = document.querySelector('#suggestions');
const dialog = document.querySelector('#preempt-dialog');
const preemptList = document.querySelector('#preempt-list');
const preemptForm = document.querySelector('#preempt-form');
const preemptError = document.querySelector('#preempt-error');
const dismissButton = document.querySelector('#dismiss-preempt');
const confirmButton = document.querySelector('#confirm-preempt');

let selectedVenue;
let mode;
let scheduleVersion = 0;
let submitting = false;
let pendingPreemption;

async function request(path, body, role) {
  const options = body === undefined
    ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  if (role) options.headers['X-Demo-Role'] = role;
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error('无法连接预约服务，请检查服务后重试。');
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = data.detail;
    const error = new Error(typeof detail === 'string' ? detail : detail?.message || '预约服务暂不可用，请稍后重试。');
    error.detail = detail;
    throw error;
  }
  return data;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function refreshPriority() {
  const canBookUrgent = mode === 'all' || (mode === 'canary' && operator.value === 'academic_admin');
  fields.priority.options[1].disabled = !canBookUrgent;
  if (!canBookUrgent) fields.priority.value = 'normal';
  priorityHint.textContent = canBookUrgent
    ? '高优先级可在确认后抢占普通预约。'
    : '当前操作人仅可提交普通预约。';
}

function renderMode() {
  const statusText = {
    off: '当前关闭，所有操作人仅可提交普通预约。',
    canary: '当前仅教务处管理员可提交高优先级预约。',
    all: '当前所有操作人均可提交高优先级预约。',
  };
  for (const button of modeButtons) {
    button.setAttribute('aria-pressed', String(button.dataset.mode === mode));
  }
  flagStatus.textContent = statusText[mode];
  refreshPriority();
}

for (const button of modeButtons) {
  button.addEventListener('click', async () => {
    if (button.dataset.mode === mode) return;
    modeButtons.forEach(item => { item.disabled = true; });
    try {
      mode = (await request('/api/feature-flags', { [flagKey]: button.dataset.mode }))[flagKey];
      renderMode();
    } catch (error) {
      flagStatus.textContent = error.message;
    } finally {
      modeButtons.forEach(item => { item.disabled = false; });
    }
  });
}
operator.addEventListener('change', refreshPriority);

function renderVenues(venues) {
  venueList.replaceChildren(...venues.map(venue => {
    const button = element('button', undefined, 'venue');
    button.type = 'button';
    button.dataset.venueId = venue.id;
    button.setAttribute('aria-pressed', 'false');
    button.append(
      element('small', venue.category),
      element('strong', venue.name),
      element('span', venue.location + ' · ' + venue.capacity + ' 人'),
    );
    button.addEventListener('click', () => selectVenue(venue));
    return button;
  }));
}

function selectVenue(venue) {
  selectedVenue = venue;
  for (const button of venueList.children) {
    button.setAttribute('aria-pressed', String(Number(button.dataset.venueId) === venue.id));
  }
  scheduleHeading.textContent = venue.name + ' · 排期';
  showFeedback('');
  loadSchedule();
}

function bookingLabel(booking) {
  return booking.start + '–' + booking.end + ' · ' + booking.title + '（' + booking.organizer + '）';
}

function renderBooking(booking) {
  const row = element('li', undefined, 'appointment');
  if (booking.status !== 'active') row.classList.add('inactive');
  if (booking.priority === 'urgent') row.classList.add('urgent');
  const time = element('span', booking.start + '–' + booking.end, 'appointment-time');
  const details = element('div', undefined, 'appointment-details');
  details.append(element('strong', booking.title), element('small', booking.organizer));
  if (booking.priority === 'urgent') details.append(element('small', '高优先级'));
  if (booking.preempt_reason) details.append(element('small', '抢占原因：' + booking.preempt_reason));

  const statuses = { active: '进行中', cancelled: '已取消', preempted: '已被抢占' };
  const status = element('div', undefined, 'appointment-status');
  status.append(element('span', statuses[booking.status], 'badge'));
  if (booking.status === 'active') {
    const button = element('button', '取消预约', 'cancel');
    button.type = 'button';
    button.setAttribute('aria-label', '取消预约：' + booking.title);
    button.addEventListener('click', () => cancelBooking(booking, button));
    status.append(button);
  }
  row.append(time, details, status);
  return row;
}

async function loadSchedule() {
  const version = ++scheduleVersion;
  const day = dateInput.value;
  if (!selectedVenue || !day) {
    agenda.replaceChildren();
    scheduleStatus.textContent = '请选择排期日期。';
    return;
  }
  scheduleStatus.textContent = '正在加载排期…';
  agenda.replaceChildren();
  try {
    const { bookings } = await request('/api/venues/' + selectedVenue.id + '/bookings?date=' + encodeURIComponent(day));
    if (version !== scheduleVersion) return;
    agenda.replaceChildren(...bookings.map(renderBooking));
    scheduleStatus.textContent = bookings.length ? '' : '当日暂无预约，可在右侧提交。';
  } catch (error) {
    if (version === scheduleVersion) scheduleStatus.textContent = error.message;
  }
}

function isCurrent(booking) {
  return booking.venue_id === selectedVenue?.id && booking.date === dateInput.value;
}

async function cancelBooking(booking, button) {
  button.disabled = true;
  try {
    await request('/api/bookings/' + booking.id + '/cancel', {});
    if (isCurrent(booking)) {
      showFeedback('预约已取消，原时段已释放。');
      loadSchedule();
    }
  } catch (error) {
    if (isCurrent(booking)) {
      showFeedback(error.message, 'error');
      loadSchedule();
    }
  }
}

function showFeedback(message, kind = 'success', detail = {}) {
  feedback.hidden = !message;
  feedback.dataset.kind = kind;
  bookingMessage.textContent = message;
  conflictList.replaceChildren(...(detail.conflicts || []).map(item => element('li', bookingLabel(item))));
  suggestionBox.hidden = !detail.suggestions?.length;
  suggestions.replaceChildren(...(detail.suggestions || []).map(slot => {
    const label = slot.start + '–' + slot.end;
    const button = element('button', label, 'secondary');
    button.type = 'button';
    button.setAttribute('aria-label', '采纳改期建议 ' + label);
    button.addEventListener('click', () => {
      fields.start.value = slot.start;
      fields.end.value = slot.end;
      showFeedback('已采纳 ' + label + '，请核对后提交。');
      fields.start.focus();
    });
    return button;
  }));
}

function showPreemption(draft, role, detail) {
  const alreadyOpen = dialog.open;
  pendingPreemption = { draft, role, token: detail.confirmation_token };
  preemptList.replaceChildren(...detail.conflicts.map(item => element('li', bookingLabel(item))));
  preemptForm.reset();
  preemptError.textContent = alreadyOpen ? '排期或确认状态已变化，请核对名单后重新确认。' : '';
  if (!alreadyOpen) dialog.showModal();
  preemptForm.elements.reason.focus();
}

function updateSubmitButton() {
  submitButton.disabled = submitting || !selectedVenue || !dateInput.value;
}

async function submitBooking(draft, role, confirmation = {}) {
  submitting = true;
  updateSubmitButton();
  confirmButton.disabled = true;
  dismissButton.disabled = true;
  try {
    const booking = await request('/api/bookings', { ...draft, ...confirmation }, role);
    if (dialog.open) dialog.close();
    if (isCurrent(draft)) {
      showFeedback(booking.priority === 'urgent' ? '高优先级预约已创建。' : '预约已创建。');
      loadSchedule();
    }
  } catch (error) {
    if (!isCurrent(draft)) return;
    if (error.detail?.code === 'confirmation_required') {
      showFeedback(error.message, 'error', error.detail);
      showPreemption(draft, role, error.detail);
    } else if (dialog.open && !error.detail) {
      preemptError.textContent = error.message;
    } else {
      if (dialog.open) dialog.close();
      showFeedback(error.message, 'error', error.detail || {});
      if (error.detail?.conflicts) loadSchedule();
    }
  } finally {
    submitting = false;
    updateSubmitButton();
    confirmButton.disabled = false;
    dismissButton.disabled = false;
  }
}

form.addEventListener('submit', event => {
  event.preventDefault();
  if (submitting || !selectedVenue || !dateInput.value) return;
  const draft = Object.fromEntries(new FormData(form));
  if (draft.start >= draft.end) {
    showFeedback('结束时间必须晚于开始时间。', 'error');
    return;
  }
  showFeedback('');
  submitBooking({ ...draft, venue_id: selectedVenue.id, date: dateInput.value }, operator.value);
});

preemptForm.addEventListener('submit', event => {
  event.preventDefault();
  if (submitting || !pendingPreemption) return;
  const reason = preemptForm.elements.reason.value.trim();
  if (!reason) {
    preemptError.textContent = '请填写抢占原因。';
    return;
  }
  const { draft, role, token } = pendingPreemption;
  preemptError.textContent = '';
  submitBooking(draft, role, { confirmation_token: token, preempt_reason: reason });
});
dismissButton.addEventListener('click', () => dialog.close());
dialog.addEventListener('cancel', event => {
  if (submitting) event.preventDefault();
});
dialog.addEventListener('close', () => {
  if (!dialog.open) pendingPreemption = undefined;
});
dateInput.addEventListener('input', () => {
  updateSubmitButton();
  showFeedback('');
  loadSchedule();
});

async function initializeVenues() {
  try {
    const { today, venues } = await request('/api/venues');
    dateInput.value = today;
    dateInput.disabled = false;
    renderVenues(venues);
    selectVenue(venues[0]);
    updateSubmitButton();
  } catch (error) {
    scheduleStatus.textContent = error.message;
  }
}

async function initializeFlags() {
  try {
    mode = (await request('/api/feature-flags'))[flagKey];
    renderMode();
    modeButtons.forEach(button => { button.disabled = false; });
  } catch (error) {
    flagStatus.textContent = error.message;
    refreshPriority();
  }
}

initializeVenues();
initializeFlags();
