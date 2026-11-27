    // Experimental reports have no Telegram database authority. Save their bookmarks locally.
    const localFavoriteCards = originalCards.filter(card => card.querySelector('.local-favorite-toggle'));
    const localFavoriteKey = 'apartment-local-favorites:v1:' + location.pathname;
    const favoriteKeys = card => JSON.parse(card.dataset.favoriteKeys || '[]');
    const favoritePanel = panels.find(panel => panel.id === 'favorites');
    const initialFavoriteCards = [...panelCards.get(favoritePanel)];
    const localFavoriteCopies = new Map();
    let localFavorites = new Set();
    try {
      const saved = JSON.parse(localStorage.getItem(localFavoriteKey) || 'null');
      localFavorites = new Set(Array.isArray(saved) ? saved.filter(key => typeof key === 'string')
        : initialFavoriteCards.flatMap(favoriteKeys));
    } catch (_) {}
    const isLocalFavorite = card => favoriteKeys(card).some(key => localFavorites.has(key));
    function updateLocalFavorites() {
      if (!localFavoriteCards.length) return;
      const cards = initialFavoriteCards.filter(card => !card.querySelector('.local-favorite-toggle'));
      for (const original of localFavoriteCards) {
        if (!isLocalFavorite(original)) continue;
        let copy = localFavoriteCopies.get(original);
        if (!copy) {
          copy = original.cloneNode(true);
          for (const gallery of copy.querySelectorAll('[data-gallery]')) delete gallery.dataset.initialized;
          localFavoriteCopies.set(original, copy);
          listings.push(copy);
          listingTags.set(copy, new Set(listingTags.get(original)));
          listingSources.set(copy, new Set(listingSources.get(original)));
          listingAreas.set(copy, listingAreas.get(original));
        }
        copy.hidden = false;
        cards.push(copy);
      }
      const grid = favoritePanel.querySelector('.grid');
      grid.replaceChildren(...cards);
      if (!cards.length) {
        const empty = document.createElement('p'); empty.className = 'empty';
        empty.textContent = 'אין עדיין מועדפים. אפשר לשמור דירה באמצעות כפתור המועדפים.';
        grid.append(empty);
      }
      panelCards.set(favoritePanel, cards);
      for (const card of listings) {
        const button = card.querySelector('.local-favorite-toggle');
        if (!button) continue;
        const saved = isLocalFavorite(card);
        button.hidden = false;
        button.textContent = saved ? '★ נשמרה' : '☆ למועדפים';
        button.classList.toggle('saved', saved);
        button.setAttribute('aria-pressed', String(saved));
      }
      favoritePanel.querySelector('.section-note').textContent = 'מועדפי הדוח הניסיוני נשמרים בדפדפן הזה בלבד, לפי קישורי המודעות. הם מוצגים כאן כשהמודעה כלולה בדוח. אין מעקב או התראות בטלגרם.';
      updateInterest();
      for (const card of cards) initializeCard(card);
    }
    document.addEventListener('click', event => {
      const button = event.target.closest('.local-favorite-toggle');
      if (!button) return;
      const card = button.closest('.listing');
      const next = new Set(localFavorites);
      for (const key of favoriteKeys(card)) { if (isLocalFavorite(card)) next.delete(key); else next.add(key); }
      try { localStorage.setItem(localFavoriteKey, JSON.stringify([...next])); }
      catch (_) { interestStatus.textContent = 'לא ניתן לשמור מועדפים בדפדפן הזה. יש לאפשר אחסון מקומי.'; return; }
      localFavorites = next;
      updateLocalFavorites(); applyFilters(); rememberState();
      interestStatus.textContent = isLocalFavorite(card) ? 'הדירה נשמרה למועדפים בדפדפן הזה בלבד.' : 'הדירה הוסרה מהמועדפים המקומיים.';
    });
    window.addEventListener('storage', event => {
      if (event.key !== localFavoriteKey && event.key !== null) return;
      try { const saved = JSON.parse(localStorage.getItem(localFavoriteKey) || '[]'); localFavorites = new Set(Array.isArray(saved) ? saved : []); }
      catch (_) { return; }
      updateLocalFavorites(); applyFilters();
    });
    updateLocalFavorites();
