    // This file is inlined into the report; choices are private to this browser/file.
    const interestTag = 'Not interested';
    const interestStorageKey = 'apartment-not-interested:v1:' + location.pathname;
    let interestChoices = new Set();
    const interestKeys = card => {
      try { return JSON.parse(card.dataset.interestKeys || '[]'); } catch (_) { return []; }
    };
    try {
      const stored = JSON.parse(localStorage.getItem(interestStorageKey) || '[]');
      if (Array.isArray(stored)) interestChoices = new Set(stored.filter(value => typeof value === 'string'));
    } catch (_) {}
    const isNotInterested = card => card.dataset.serverDismissed === 'true' || interestKeys(card).some(key => interestChoices.has(key));
    const interestStatus = document.querySelector('.interest-status');
    function updateInterest() {
      for (const card of listings) {
        const marked = isNotInterested(card);
        const tags = listingTags.get(card);
        if (marked) tags.add(interestTag); else tags.delete(interestTag);
        const badge = card.querySelector('.not-interested');
        if (badge) badge.hidden = !marked;
        const button = card.querySelector('.interest-toggle');
        if (button) {
          button.hidden = card.dataset.serverDismissed === 'true';
          button.textContent = marked ? 'ביטול ״לא מעוניין״' : 'לא מעוניין';
          button.setAttribute('aria-pressed', String(marked));
        }
      }
      for (const tab of buttons) {
        if (tab.dataset.tab === 'originals') continue;
        const panel = panels.find(panel => panel.id === tab.dataset.tab);
        const count = panelCards.get(panel).filter(card => !isNotInterested(card)).length;
        tab.dataset.count = count;
        tab.textContent = tab.textContent.replace(/\(\d+\)/, '(' + count + ')');
        const metric = document.querySelector('[data-count-for="' + panel.id + '"]');
        if (metric) metric.textContent = count;
      }
      const highlights = [...document.querySelectorAll('.highlight[data-interest-keys]')];
      for (const card of highlights) card.hidden = isNotInterested(card);
      if (highlights.length) document.querySelector('.overview').hidden = highlights.every(card => card.hidden);
    }
    document.addEventListener('click', event => {
      const button = event.target.closest('.interest-toggle');
      if (!button) return;
      const card = button.closest('.listing');
      const marked = !isNotInterested(card);
      const next = new Set(interestChoices);
      for (const key of interestKeys(card)) { if (marked) next.add(key); else next.delete(key); }
      try { localStorage.setItem(interestStorageKey, JSON.stringify([...next])); }
      catch (_) {
        interestStatus.textContent = 'לא ניתן לשמור את הבחירה בדפדפן הזה. אפשר לאפשר אחסון מקומי ולנסות שוב.';
        return;
      }
      interestChoices = next;
      updateInterest();
      applyFilters();
      rememberState();
      interestStatus.textContent = marked ? 'סומנה ״לא מעוניין״. הדירה תופיע רק בכל הפרסומים; אפשר לבטל שם את הסימון.' : 'הסימון בוטל. הדירה זמינה שוב במדורים המתאימים.';
    });
    window.addEventListener('storage', event => {
      if (event.key !== interestStorageKey && event.key !== null) return;
      try {
        const stored = JSON.parse(localStorage.getItem(interestStorageKey) || '[]');
        interestChoices = new Set(Array.isArray(stored) ? stored.filter(value => typeof value === 'string') : []);
      } catch (_) { return; }
      updateInterest(); applyFilters();
    });
    updateInterest();
