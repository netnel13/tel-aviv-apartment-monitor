    // Variable-height grid window. Detached cards retain disclosure and gallery state.
    class ListingWindow {
      constructor(panel, cards, initialize) {
        this.panel = panel;
        this.grid = panel.querySelector('.grid');
        this.initialize = initialize;
        this.items = null;
        this.rows = [];
        this.prefix = [0];
        this.frame = 0;
        this.columns = this.columnCount();
        this.full = false;
        this.printing = false;
        this.toggle = panel.querySelector('.original-show-all');
        this.status = panel.querySelector('.original-range');
        this.toggle.hidden = cards.length <= 40;
        this.grid.classList.add('virtual-grid');
        this.grid.style.overflowAnchor = 'none';
        this.empty = this.grid.querySelector('.empty');
        this.observer = new ResizeObserver(entries => this.measure(entries));
        this.toggle.addEventListener('click', () => {
          this.full = !this.full;
          this.toggle.textContent = this.full ? 'חזרה לתצוגה מהירה' : 'הצגת הכול לחיפוש בדף';
          this.toggle.setAttribute('aria-pressed', String(this.full));
          this.render(true);
        });
        window.addEventListener('scroll', () => this.schedule(), {passive: true});
        this.width = this.grid.clientWidth;
        window.addEventListener('resize', () => {
          if (this.columnCount() !== this.columns || this.grid.clientWidth !== this.width) {
            this.width = this.grid.clientWidth;
            this.columns = this.columnCount();
            this.rebuild();
          }
          this.schedule();
        });
        window.addEventListener('beforeprint', () => { this.printing = true; this.render(true); });
        window.addEventListener('afterprint', () => { this.printing = false; this.render(true); });
      }
      columnCount() { return matchMedia('(max-width: 860px)').matches ? 1 : 2; }
      active() { return !this.panel.hidden && !document.documentElement.classList.contains('loading-tabs'); }
      position() {
        if (!this.active() || !this.items?.length || this.full) return null;
        const offset = -this.grid.getBoundingClientRect().top;
        if (offset < 0) return null;
        for (let i = this.start; i < this.end; i++) {
          const bounds = this.rows[i].element?.getBoundingClientRect();
          if (bounds && bounds.top <= 0 && bounds.bottom > 0) return {id: this.rows[i].cards[0].dataset.listingId, offset: -bounds.top};
        }
        const row = this.rowAt(offset);
        return {id: this.rows[row].cards[0].dataset.listingId, offset: offset - this.prefix[row]};
      }
      restore(position) {
        if (!position || !this.items?.length) return;
        const index = this.items.findIndex(card => card.dataset.listingId === position.id);
        if (index < 0) return;
        this.restoring = {row: Math.floor(index / this.columns), offset: Math.max(0, Number(position.offset) || 0)};
        const top = scrollY + this.grid.getBoundingClientRect().top;
        window.scrollTo(0, top + this.prefix[this.restoring.row] + this.restoring.offset);
        this.render(true);
      }
      setItems(items) {
        if (this.items && items.length === this.items.length && items.every((card, i) => card === this.items[i])) {
          this.schedule(); return;
        }
        this.items = items;
        this.rebuild();
        this.render(true);
      }
      rebuild() {
        this.observer.disconnect();
        this.rows = [];
        for (let i = 0; i < (this.items || []).length; i += this.columns) {
          this.rows.push({cards: this.items.slice(i, i + this.columns), element: null, height: null});
        }
        this.buildPrefix();
        this.start = this.end = -1;
      }
      buildPrefix() {
        this.prefix = [0];
        for (const row of this.rows) this.prefix.push(this.prefix.at(-1) + (row.height ?? 872));
      }
      rowAt(offset) {
        let low = 0, high = this.rows.length;
        while (low < high) {
          const mid = (low + high) >>> 1;
          if (this.prefix[mid + 1] <= offset) low = mid + 1; else high = mid;
        }
        return Math.min(low, Math.max(0, this.rows.length - 1));
      }
      schedule() {
        if (!this.active() || this.frame) return;
        this.frame = requestAnimationFrame(() => { this.frame = 0; this.render(); });
      }
      measure(entries) {
        if (!this.active() || this.full || this.printing || this.items.length <= 40) return;
        const offset = Math.max(0, -this.grid.getBoundingClientRect().top);
        const anchor = this.rowAt(offset), oldTop = this.prefix[anchor];
        let changed = false;
        for (const entry of entries) {
          const index = Number(entry.target.dataset.virtualRow);
          const row = this.rows[index];
          if (!row || row.element !== entry.target || !entry.target.isConnected) continue;
          const height = Math.ceil(entry.borderBoxSize?.[0]?.blockSize ?? entry.target.getBoundingClientRect().height);
          if (height > 0 && height !== row.height) { row.height = height; changed = true; }
        }
        if (!changed) return;
        this.buildPrefix();
        const shift = this.prefix[anchor] - oldTop;
        if (this.restoring) {
          const target = this.restoring;
          const top = scrollY + this.grid.getBoundingClientRect().top;
          window.scrollTo(0, top + this.prefix[target.row] + target.offset);
          if (this.rows.slice(this.start, this.end).every(row => row.height !== null)) this.restoring = null;
        } else if (offset > 0 && shift) window.scrollBy(0, shift);
        this.render(true);
      }
      render(force = false) {
        if (!this.active()) return;
        const all = this.full || this.printing || this.items.length <= 40;
        const top = this.grid.getBoundingClientRect().top;
        const start = all ? 0 : Math.max(0, this.rowAt(Math.max(0, -top)) - 3);
        const end = all ? this.rows.length : Math.min(this.rows.length, this.rowAt(Math.max(0, innerHeight - top)) + 4);
        if (!force && start === this.start && end === this.end) return;
        this.start = start; this.end = end;
        this.observer.disconnect();
        const previousScroll = scrollY;
        const focused = this.grid.contains(document.activeElement) ? document.activeElement : null;
        const fragment = document.createDocumentFragment();
        const spacer = height => {
          const node = document.createElement('div');
          node.className = 'virtual-spacer'; node.setAttribute('aria-hidden', 'true');
          node.style.height = Math.max(0, height) + 'px'; fragment.append(node);
        };
        spacer(this.prefix[start]);
        for (let i = start; i < end; i++) {
          const row = this.rows[i];
          if (!row.element) {
            row.element = document.createElement('div');
            row.element.className = 'virtual-row'; row.element.dataset.virtualRow = i;
            for (const card of row.cards) { card.hidden = false; row.element.append(card); }
          }
          fragment.append(row.element);
        }
        spacer(this.prefix.at(-1) - this.prefix[end]);
        if (!this.items.length && this.empty) fragment.append(this.empty);
        // Avoid losing keyboard focus when a retained row moves through a fragment.
        this.grid.replaceChildren(fragment);
        if (scrollY !== previousScroll) window.scrollTo(0, previousScroll);
        for (let i = start; i < end; i++) for (const card of this.rows[i].cards) this.initialize(card);
        if (focused?.isConnected) focused.focus({preventScroll: true});
        if (!all) for (let i = start; i < end; i++) this.observer.observe(this.rows[i].element);
        this.grid.dataset.mountedCards = Math.min(this.items.length, end*this.columns) - start*this.columns;
        this.grid.dataset.totalCards = this.items.length;
        this.status.textContent = this.items.length ? 'מוצגים ' + (start*this.columns+1) + '–' + Math.min(this.items.length, end*this.columns) + ' מתוך ' + this.items.length + (all ? '' : ' · מודעות נוספות מוצגות בגלילה') : '';
      }
    }
