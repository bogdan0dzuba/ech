(() => {
  const form = document.querySelector('.radar-tools');
  if (!form) return;
  const buttons = [...form.querySelectorAll('[data-p]')];
  const months = [...document.querySelectorAll('.radar-month')];
  const empty = document.querySelector('.radar-empty');
  const year = form.querySelector('select');
  const query = form.querySelector('[type=search]');
  const major = form.querySelector('[type=checkbox]');
  let platform = '';
  function render() {
    const term = query.value.trim().toLowerCase();
    let n = 0;
    for (const button of buttons) button.setAttribute('aria-pressed', String(platform === button.dataset.p));
    for (const month of months) {
      const before = n;
      for (const item of month.querySelectorAll('.radar-item')) {
        const d = item.dataset;
        const match = platform === '@alice' ? d.ai === 'alice' : platform === '@ai' ? !!d.ai : !platform || platform === d.platform;
        item.hidden = !match || (year.value && year.value !== d.yr) || (major.checked && d.major !== 'major') || !item.textContent.toLowerCase().includes(term);
        if (!item.hidden) item.classList.toggle('right', n++ % 2 === 1);
      }
      month.hidden = before === n;
    }
    empty.hidden = n !== 0;
  }
  buttons.forEach(button => button.addEventListener('click', () => { platform = button.dataset.p; render(); }));
  form.addEventListener('input', render);
  form.addEventListener('submit', event => event.preventDefault());
  empty.querySelector('button').addEventListener('click', () => { form.reset(); platform = ''; render(); buttons[0].focus(); });
  form.hidden = false;
  render();
})();
