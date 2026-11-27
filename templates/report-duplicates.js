    // One shared search dialog; virtual cards do not each get a large option list.
    const duplicateEntries = new Map();
    for (const card of listings) {
      const id = card.dataset.listingId;
      if (!id || duplicateEntries.has(id)) continue;
      duplicateEntries.set(id, {id, members: JSON.parse(card.dataset.duplicateMembers || '[]'), bot: card.dataset.duplicateBot,
        title: card.querySelector('.street')?.textContent || '', price: card.querySelector('.price')?.textContent || ''});
    }
    const duplicateDialog = document.createElement('dialog'); duplicateDialog.className = 'duplicate-dialog'; duplicateDialog.dir = 'rtl';
    duplicateDialog.innerHTML = '<h2>איחוד שתי מודעות לדירה אחת</h2><p class="duplicate-origin"></p><label>חיפוש מודעה לפי רחוב או מספר מקור<input type="search" class="duplicate-search" autocomplete="off"></label><div class="duplicate-results"></div><p class="duplicate-selection" role="status"></p><a class="action duplicate-confirm" target="_blank" rel="noopener" hidden>אישור האיחוד בטלגרם</a> <button type="button" class="filter-clear duplicate-close">סגירה</button><p>לאחר האישור בטלגרם יש לרענן את הדוח. התמונות וקישורי המקור נשמרים.</p>';
    document.body.append(duplicateDialog);
    const duplicateSearch = duplicateDialog.querySelector('.duplicate-search');
    const duplicateResults = duplicateDialog.querySelector('.duplicate-results');
    const duplicateConfirm = duplicateDialog.querySelector('.duplicate-confirm');
    const duplicateSelection = duplicateDialog.querySelector('.duplicate-selection');
    let duplicateOrigin = null;
    const describeDuplicate = entry => '#' + entry.id + ' · ' + entry.title + ' · ' + entry.price;
    function renderDuplicateResults() {
      duplicateResults.replaceChildren(); duplicateConfirm.hidden = true; duplicateSelection.textContent = '';
      const query = duplicateSearch.value.trim().toLocaleLowerCase('he');
      if (!query) { duplicateSelection.textContent = 'הקלידו רחוב או מספר מודעה כדי לבחור את הדירה לאיחוד.'; return; }
      const matches = [...duplicateEntries.values()].filter(entry => entry.id !== duplicateOrigin.id &&
        !entry.members.some(id => duplicateOrigin.members.includes(id)) &&
        (describeDuplicate(entry).toLocaleLowerCase('he').includes(query) || entry.members.some(id => String(id) === query))).slice(0,12);
      if (!matches.length) duplicateSelection.textContent = 'לא נמצאה מודעה אחרת בחיפוש הזה.';
      for (const entry of matches) {
        const choice = document.createElement('button'); choice.type = 'button'; choice.className = 'filter-clear'; choice.textContent = describeDuplicate(entry);
        choice.addEventListener('click', () => {
          duplicateSelection.textContent = 'לאיחוד עם: ' + describeDuplicate(entry);
          duplicateConfirm.href = 'https://t.me/' + encodeURIComponent(duplicateOrigin.bot) + '?start=merge_' + duplicateOrigin.id + '_' + entry.id;
          duplicateConfirm.hidden = false;
        });
        duplicateResults.append(choice);
      }
    }
    for (const card of listings) {
      const button = card.querySelector('.duplicate-picker');
      if (!button || !card.dataset.duplicateBot || typeof duplicateDialog.showModal !== 'function') continue;
      button.hidden = false;
      button.addEventListener('click', () => {
        duplicateOrigin = duplicateEntries.get(card.dataset.listingId);
        duplicateDialog.querySelector('.duplicate-origin').textContent = 'המודעה הנוכחית: ' + describeDuplicate(duplicateOrigin);
        duplicateSearch.value = ''; renderDuplicateResults(); duplicateDialog.showModal(); duplicateSearch.focus();
      });
    }
    duplicateSearch.addEventListener('input', renderDuplicateResults);
    duplicateDialog.querySelector('.duplicate-close').addEventListener('click', () => duplicateDialog.close());
