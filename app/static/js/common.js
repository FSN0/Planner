// app/static/js/common.js

var t = window.SP_T || function (key) { return key; };

window.SP_lang = function () {
    var loc = String(window.SP_LOCALE || (document.documentElement && document.documentElement.lang) || 'es');
    return loc.replace('_', '-').toLowerCase().split('-')[0] || 'es';
};

window.SP_dateLocale = function () {
    var map = { es: 'es-ES', en: 'en-GB', pt: 'pt-PT', fr: 'fr-FR' };
    var lang = window.SP_lang();
    return map[lang] || lang || 'es-ES';
};

if (window.moment && typeof window.moment.locale === 'function') {
    try { window.moment.locale(window.SP_lang()); } catch (e) { /* ignore */ }
}

// Configuración global para AJAX (CSRF Token)
// Esto evita errores "400 Bad Request - CSRF token missing" en el futuro
$.ajaxSetup({
    beforeSend: function(xhr, settings) {
        if (!/^(GET|HEAD|OPTIONS|TRACE)$/i.test(settings.type) && !this.crossDomain) {
            var csrf_token = $('meta[name=csrf-token]').attr('content');
            // Si no hay meta tag, intentamos buscarlo en un input hidden común
            if (!csrf_token) {
                csrf_token = $('input[name="csrf_token"]').val();
            }
            if (csrf_token) {
                xhr.setRequestHeader("X-CSRFToken", csrf_token);
            }
        }
    }
});

console.log("Common JS loaded - AJAX Setup Complete");

/**
 * Select2 con dropdown en body + position:fixed anclado al campo.
 * Evita que overflow/scroll de paneles/modales recorte o “cierre” el listado.
 */
window.SignaPlanSelect2 = window.SignaPlanSelect2 || {
    _reposition($select) {
        if (!$select || !$select.length || !$select.data('select2')) return;
        const $dropdown = $select.data('select2').$dropdown;
        const $container = $select.data('select2').$container;
        if (!$dropdown || !$dropdown.length || !$container || !$container.length) return;
        if (!$dropdown.parent().length) return;
        const rect = $container[0].getBoundingClientRect();
        const dropH = $dropdown.outerHeight() || 280;
        const spaceBelow = window.innerHeight - rect.bottom;
        const openAbove = spaceBelow < Math.min(dropH, 220) && rect.top > spaceBelow;
        const width = Math.max(rect.width, 220);
        $dropdown.css({
            position: 'fixed',
            left: rect.left + 'px',
            width: width + 'px',
            top: openAbove ? 'auto' : (rect.bottom + 2) + 'px',
            bottom: openAbove ? (window.innerHeight - rect.top + 2) + 'px' : 'auto',
            zIndex: 20050,
        });
    },
    bindFixedDropdown($select, scrollRoots) {
        if (!$select || !$select.length || typeof $ === 'undefined' || !$.fn.select2) return;

        // Re-bind limpio si el select se reutiliza tras destroy()
        const prevCleanup = $select.data('signaplan-select2-cleanup');
        if (typeof prevCleanup === 'function') prevCleanup();

        const reposition = () => window.SignaPlanSelect2._reposition($select);
        const onScrollOrResize = () => {
            if ($select.data('select2') && $select.select2('isOpen')) reposition();
        };
        const roots = (scrollRoots || []).filter(Boolean);

        const cleanup = () => {
            roots.forEach((el) => {
                el.removeEventListener('scroll', onScrollOrResize);
            });
            window.removeEventListener('scroll', onScrollOrResize, true);
            window.removeEventListener('resize', onScrollOrResize);
            $select.off('.signaplanFixed');
            $select.removeData('signaplan-select2-fixed');
            $select.removeData('signaplan-select2-cleanup');
        };

        $select.data('signaplan-select2-cleanup', cleanup);
        $select.data('signaplan-select2-fixed', true);

        $select.on('select2:open.signaplanFixed', function () {
            requestAnimationFrame(reposition);
            setTimeout(reposition, 0);
            setTimeout(reposition, 50);
        });
        $select.on('select2:destroy.signaplanFixed', cleanup);

        roots.forEach((el) => {
            el.addEventListener('scroll', onScrollOrResize, { passive: true });
        });
        window.addEventListener('scroll', onScrollOrResize, true);
        window.addEventListener('resize', onScrollOrResize);
    },
};

// Bootstrap modal: no atrapar el foco del buscador Select2 (dropdown en body)
$(document).on('focusin.bs.modal', function (e) {
    if ($(e.target).closest('.select2-container, .select2-dropdown').length) {
        e.stopImmediatePropagation();
    }
});

/**
 * Función maestra para filtrar tablas.
 * Busca texto dentro de la celda o dentro de elementos específicos con clase .jefe-display (para tu listado de obras).
 * @param {string} tableId - ID de la tabla HTML.
 * @param {number} colIndex - Índice de la columna (0, 1, 2...).
 * @param {string} value - El texto que se está escribiendo.
 */
function filterTable(tableId, colIndex, value) {
    var filter = value.toUpperCase();
    var table = document.getElementById(tableId);
    if (!table) return;

    var tr = table.getElementsByTagName("tr");

    // Empezamos loop. Detectamos si es cabecera para saltarla.
    for (var i = 0; i < tr.length; i++) {
        // Si la fila tiene <th>, es cabecera, saltamos.
        if (tr[i].getElementsByTagName("th").length > 0) continue;

        var td = tr[i].getElementsByTagName("td")[colIndex];
        if (td) {
            var txtValue = "";
            
            var specialNode = td.querySelector('.jefe-trigger, .jefe-display');
            if (specialNode && !specialNode.classList.contains('d-none')) {
                txtValue = specialNode.textContent || specialNode.innerText;
            } else {
                txtValue = td.textContent || td.innerText;
            }

            if (txtValue.toUpperCase().indexOf(filter) > -1) {
                tr[i].style.display = "";
            } else {
                tr[i].style.display = "none";
            }
        }
    }
}

function getAdminTableRowSearchText(row) {
    if (!row || !row.cells) return "";
    var parts = [];
    Array.prototype.forEach.call(row.cells, function (td) {
        if (td.dataset.sortValue) parts.push(td.dataset.sortValue);
        var specialNode = td.querySelector(".jefe-trigger, .jefe-display");
        if (specialNode && !specialNode.classList.contains("d-none")) {
            parts.push(specialNode.textContent || specialNode.innerText || "");
        } else {
            parts.push(td.textContent || td.innerText || "");
        }
    });
    return parts.join(" ").replace(/\s+/g, " ").trim();
}

/** Búsqueda global en móvil: texto en cualquier columna (incl. ocultas en móvil). */
function filterTableAll(tableId, value) {
    var table = document.getElementById(tableId);
    if (!table) return;
    var filter = (value || "").toUpperCase().trim();
    var tbody = table.tBodies[0];
    if (!tbody) return;

    var visible = 0;
    tbody.querySelectorAll("tr").forEach(function (tr) {
        if (tr.classList.contains("table-empty-state")) return;
        if (tr.classList.contains("audit-desvio-detail")) return; // se sincroniza con su fila main
        if (tr.querySelector("th")) {
            tr.style.display = "none";
            return;
        }
        if (!filter) {
            tr.style.display = "";
            visible++;
            var clearId = tr.getAttribute("data-desvio-toggle");
            if (clearId) {
                var clearDetail = document.getElementById("desvio-detail-" + clearId);
                if (clearDetail) clearDetail.style.display = "";
            }
            return;
        }
        var haystack = getAdminTableRowSearchText(tr).toUpperCase();
        var match = haystack.indexOf(filter) > -1;
        tr.style.display = match ? "" : "none";
        var detailId = tr.getAttribute("data-desvio-toggle");
        if (detailId) {
            var detail = document.getElementById("desvio-detail-" + detailId);
            if (detail) {
                // Si la fila está filtrada fuera, oculta el detalle; si coincide, no fuerces abierto.
                if (!match) detail.style.display = "none";
                else if (detail.hidden) detail.style.display = "none";
                else detail.style.display = "";
            }
        }
        if (match) visible++;
    });

    var host = table.closest(".admin-table-scroll, .audit-table-wrap, .aus-table-wrap, .admin-panel-flush, .admin-panel");
    if (!host) return;
    var emptyEl = host.querySelector(".sp-mobile-table-search-empty[data-table-id='" + tableId + "']");
    if (!filter) {
        if (emptyEl) emptyEl.hidden = true;
        return;
    }
    if (!emptyEl) {
        emptyEl = document.createElement("p");
        emptyEl.className = "sp-mobile-table-search-empty";
        emptyEl.dataset.tableId = tableId;
        emptyEl.setAttribute("role", "status");
        var searchBar = host.querySelector(".sp-mobile-table-search[data-table-id='" + tableId + "']");
        if (searchBar && searchBar.nextSibling) {
            host.insertBefore(emptyEl, searchBar.nextSibling);
        } else {
            host.appendChild(emptyEl);
        }
    }
    emptyEl.textContent = visible === 0 ? t("Sin resultados") : "";
    emptyEl.hidden = visible !== 0;
}

function initMobileTableSearch() {
    var tFn = window.SP_T || function (key) { return key; };
    document.querySelectorAll("table.filterable-table[id], table.audit-sortable-table[id]").forEach(function (table) {
        var tableId = table.id;
        if (!tableId || table.dataset.mobileSearchReady === "1") return;
        if (!table.tBodies.length || !getAdminTableDataRows(table.tBodies[0]).length) return;

        var host = table.closest(".admin-table-scroll, .audit-table-wrap, .aus-table-wrap, .sync-preview-table-wrap, .sync-log-table-wrap, .ratings-table-wrap, .admin-panel-flush, .admin-panel");
        if (!host || host.querySelector(".sp-mobile-table-search[data-table-id='" + tableId + "']")) return;

        table.dataset.mobileSearchReady = "1";

        var wrap = document.createElement("div");
        wrap.className = "sp-mobile-table-search";
        wrap.dataset.tableId = tableId;
        wrap.innerHTML =
            '<label class="sp-mobile-table-search-field">' +
            '<i class="fas fa-search sp-mobile-table-search-icon" aria-hidden="true"></i>' +
            '<input type="search" class="sp-mobile-table-search-input" ' +
            'placeholder="' + tFn("Buscar…") + '" autocomplete="off" enterkeyhint="search" ' +
            'aria-label="' + tFn("Buscar en la lista") + '">' +
            "</label>" +
            '<button type="button" class="sp-mobile-table-search-clear" hidden ' +
            'aria-label="' + tFn("Limpiar búsqueda") + '">' +
            '<i class="fas fa-times" aria-hidden="true"></i></button>';

        // La tabla no siempre es hija directa del contenedor: insertar antes del
        // ancestro que sí lo es (antes reventaba y cortaba el resto de la inicialización).
        var anchor = table;
        while (anchor && anchor.parentNode !== host) anchor = anchor.parentNode;
        host.insertBefore(wrap, anchor || host.firstChild);

        var input = wrap.querySelector(".sp-mobile-table-search-input");
        var clearBtn = wrap.querySelector(".sp-mobile-table-search-clear");

        function syncClear() {
            var hasValue = !!(input.value || "").trim();
            clearBtn.hidden = !hasValue;
        }

        input.addEventListener("input", function () {
            filterTableAll(tableId, input.value);
            syncClear();
        });
        input.addEventListener("search", function () {
            if (!input.value) filterTableAll(tableId, "");
            syncClear();
        });
        clearBtn.addEventListener("click", function () {
            input.value = "";
            filterTableAll(tableId, "");
            syncClear();
            input.focus();
        });
    });
}

// =========================================================================
// ORDENACIÓN DE TABLAS ADMIN (obras, personal, subcontratas…)
// =========================================================================
const _adminTableOriginalOrder = {};

function getAdminTableDataRows(tbody) {
    if (!tbody) return [];
    var rows = Array.from(tbody.querySelectorAll('tr.data-row, tr.audit-data-row'));
    if (rows.length === 0) {
        rows = Array.from(tbody.querySelectorAll('tr.fila-fichaje-auditoria'));
    }
    return rows;
}

function captureAdminTableOrder(tableId) {
    const tbody = document.querySelector('#' + tableId + ' tbody');
    if (!tbody) return;
    _adminTableOriginalOrder[tableId] = getAdminTableDataRows(tbody);
}

function captureAllAdminTables() {
    document.querySelectorAll('table.filterable-table[id], table.audit-sortable-table[id]').forEach(function(table) {
        captureAdminTableOrder(table.id);
    });
}

function resetAdminSortIcons(tableId, exceptTh) {
    document.querySelectorAll('#' + tableId + ' .sortable-col').forEach(function(th) {
        if (th === exceptTh) return;
        th.dataset.sort = 'none';
        const icon = th.querySelector('.sort-icon');
        if (icon) icon.className = 'fas fa-sort sort-icon';
    });
}

function getAdminCellSortValue(row, colIndex) {
    const cell = row.cells[colIndex];
    if (!cell) return '';
    if (cell.dataset.sortValue !== undefined && cell.dataset.sortValue !== '') return cell.dataset.sortValue;
    if (cell.dataset.order !== undefined && cell.dataset.order !== '') return cell.dataset.order;
    if (cell.dataset.sort !== undefined && cell.dataset.sort !== '') return cell.dataset.sort;
    return (cell.textContent || '').trim();
}

function getAdminCellSortTier(row, colIndex) {
    const cell = row.cells[colIndex];
    if (!cell || cell.dataset.sortTier === undefined) return 1;
    return parseInt(cell.dataset.sortTier, 10) || 0;
}

/** Parsea fechas en Ymd, ISO, dd/mm/yyyy, dd/mm/yy o dd/mm (año actual). */
function parseAdminDateSortValue(raw) {
    if (raw === null || raw === undefined) return 0;
    var s = String(raw).trim();
    if (!s) return 0;

    if (/^\d{12}$/.test(s)) {
        return new Date(
            parseInt(s.slice(0, 4), 10),
            parseInt(s.slice(4, 6), 10) - 1,
            parseInt(s.slice(6, 8), 10),
            parseInt(s.slice(8, 10), 10),
            parseInt(s.slice(10, 12), 10)
        ).getTime();
    }

    if (/^\d{8}$/.test(s)) {
        return new Date(
            parseInt(s.slice(0, 4), 10),
            parseInt(s.slice(4, 6), 10) - 1,
            parseInt(s.slice(6, 8), 10)
        ).getTime();
    }

    var iso = Date.parse(s);
    if (!isNaN(iso) && /^\d{4}-\d{2}-\d{2}/.test(s)) return iso;

    var m = s.match(/(\d{1,2})\/(\d{1,2})\/(\d{2,4})/);
    if (m) {
        var y = m[3].length === 2 ? 2000 + parseInt(m[3], 10) : parseInt(m[3], 10);
        return new Date(y, parseInt(m[2], 10) - 1, parseInt(m[1], 10)).getTime();
    }

    m = s.match(/(\d{1,2})\/(\d{1,2})\/(\d{2,4})\s+(\d{1,2}):(\d{2})/);
    if (m) {
        var y2 = m[3].length === 2 ? 2000 + parseInt(m[3], 10) : parseInt(m[3], 10);
        return new Date(
            y2, parseInt(m[2], 10) - 1, parseInt(m[1], 10),
            parseInt(m[4], 10), parseInt(m[5], 10)
        ).getTime();
    }

    m = s.match(/(\d{1,2})\/(\d{1,2})/);
    if (m) {
        var year = new Date().getFullYear();
        return new Date(year, parseInt(m[2], 10) - 1, parseInt(m[1], 10)).getTime();
    }

    return 0;
}

function parseAdminTimeSortValue(raw) {
    if (!raw) return 0;
    var s = String(raw).trim().replace(':', '');
    if (/^\d{3,4}$/.test(s)) return parseInt(s, 10);
    var m = s.match(/(\d{1,2}):(\d{2})/);
    if (m) return parseInt(m[1], 10) * 100 + parseInt(m[2], 10);
    return 0;
}

function compareAdminSortValues(valA, valB, sortType) {
    if (sortType === 'date') {
        return parseAdminDateSortValue(valA) - parseAdminDateSortValue(valB);
    }
    if (sortType === 'time') {
        return parseAdminTimeSortValue(valA) - parseAdminTimeSortValue(valB);
    }
    return String(valA).toLowerCase().localeCompare(
        String(valB).toLowerCase(),
        undefined,
        { numeric: true, sensitivity: 'base' }
    );
}

function compareAdminRows(a, b, colIndex, sortType) {
    if (sortType === 'rating') {
        var tierA = getAdminCellSortTier(a, colIndex);
        var tierB = getAdminCellSortTier(b, colIndex);
        if (tierA !== tierB) return tierB - tierA;
    }
    return compareAdminSortValues(
        getAdminCellSortValue(a, colIndex),
        getAdminCellSortValue(b, colIndex),
        sortType === 'rating' ? 'text' : sortType
    );
}

function sortAdminTableWithState(thElement, forcedState) {
    const table = thElement.closest('table');
    if (!table || !table.id) return;
    const tableId = table.id;
    const colIndex = parseInt(thElement.dataset.colIndex, 10);
    const sortType = thElement.dataset.sortType || 'text';
    const tbody = table.querySelector('tbody');
    const rows = getAdminTableDataRows(tbody);
    if (rows.length === 0 || isNaN(colIndex)) return;

    const newState = forcedState;
    const icon = thElement.querySelector('.sort-icon');

    resetAdminSortIcons(tableId, thElement);
    thElement.dataset.sort = newState;

    if (icon) {
        if (newState === 'asc') icon.className = 'fas fa-sort-up sort-icon';
        else if (newState === 'desc') icon.className = 'fas fa-sort-down sort-icon';
        else icon.className = 'fas fa-sort sort-icon';
    }

    if (newState === 'none') {
        const original = _adminTableOriginalOrder[tableId];
        if (original) {
            original.forEach(function(row) {
                tbody.appendChild(row);
                var detailId = row.getAttribute('data-desvio-toggle');
                if (detailId) {
                    var detail = document.getElementById('desvio-detail-' + detailId);
                    if (detail) tbody.appendChild(detail);
                }
            });
        }
        return;
    }

    rows.sort(function(a, b) {
        const cmp = compareAdminRows(a, b, colIndex, sortType);
        return newState === 'asc' ? cmp : -cmp;
    });
    rows.forEach(function(row) {
        tbody.appendChild(row);
        var detailId = row.getAttribute('data-desvio-toggle');
        if (detailId) {
            var detail = document.getElementById('desvio-detail-' + detailId);
            if (detail) tbody.appendChild(detail);
        }
    });
}

function sortAdminTable(thElement) {
    const sortType = thElement.dataset.sortType || 'text';
    const currentState = thElement.dataset.sort || 'none';
    let newState;
    if (sortType === 'date' || sortType === 'time') {
        newState = currentState === 'none' ? 'desc' : currentState === 'desc' ? 'asc' : 'none';
    } else {
        newState = currentState === 'none' ? 'asc' : currentState === 'asc' ? 'desc' : 'none';
    }
    sortAdminTableWithState(thElement, newState);
}

/** Orden por fecha descendente al cargar (auditoría, etc.). */
function applyDefaultDateSort(tableId, colIndex) {
    const th = document.querySelector(
        '#' + tableId + ' thead .sortable-col[data-col-index="' + colIndex + '"]'
    );
    if (!th) return;
    if (!_adminTableOriginalOrder[tableId]) captureAdminTableOrder(tableId);
    sortAdminTableWithState(th, 'desc');
}

function getCsrfToken() {
    var value = "; " + document.cookie;
    var parts = value.split("; csrf_token=");
    if (parts.length === 2) return parts.pop().split(";").shift();
    var meta = document.querySelector('meta[name=csrf-token]');
    return meta ? meta.content : '';
}

function bulkJsonPost(url, payload) {
    return fetch(url, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCsrfToken()
        },
        body: JSON.stringify(payload)
    }).then(function(r) { return r.json(); });
}

function initBulkSelection(config) {
    var table = document.getElementById(config.tableId);
    if (!table) return;

    var selectAll = config.selectAllId ? document.getElementById(config.selectAllId) : null;
    var toolbar = config.toolbarId ? document.getElementById(config.toolbarId) : null;
    var countEl = config.countId ? document.getElementById(config.countId) : null;
    var checkboxSelector = config.checkboxClass.indexOf('.') === 0
        ? config.checkboxClass
        : '.' + config.checkboxClass;

    function update() {
        var checked = table.querySelectorAll(checkboxSelector + ':checked');
        if (countEl) countEl.textContent = checked.length;
        if (toolbar) toolbar.classList.toggle('d-none', checked.length === 0);
        if (checked.length === 0 && selectAll) selectAll.checked = false;
    }

    if (selectAll) {
        selectAll.addEventListener('change', function(e) {
            table.querySelectorAll(checkboxSelector).forEach(function(cb) {
                cb.checked = e.target.checked;
            });
            update();
        });
    }

    table.querySelectorAll(checkboxSelector).forEach(function(cb) {
        cb.addEventListener('change', update);
    });
}

function getCheckedIds(tableId, checkboxClass) {
    var table = document.getElementById(tableId);
    if (!table) return [];
    var sel = checkboxClass.indexOf('.') === 0 ? checkboxClass : '.' + checkboxClass;
    return Array.from(table.querySelectorAll(sel + ':checked')).map(function(cb) {
        return cb.value;
    });
}


/**
 * Tuerca en cabeceras de listas: mostrar/ocultar columnas (preferencia en localStorage).
 */
function _spColPrefsKey(tableId) {
    return 'sp.table.cols.' + tableId;
}

function _spColPrefsSlug(label, index) {
    var s = String(label || '').toLowerCase();
    try {
        s = s.normalize('NFD').replace(/[\u0300-\u036f]/g, '');
    } catch (e) { /* ignore */ }
    s = s.replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '');
    return s || ('col_' + index);
}

function _spTableHasDataTables(table) {
    try {
        return !!(window.jQuery && $.fn.DataTable && $.fn.DataTable.isDataTable(table));
    } catch (e) {
        return false;
    }
}

function _spRowSkipsColPrefs(tr) {
    if (!tr) return true;
    if (tr.classList.contains('audit-desvio-detail')) return true;
    if (tr.classList.contains('audit-lazy-placeholder')) return true;
    if (tr.cells.length === 1 && tr.cells[0] && tr.cells[0].colSpan > 1) return true;
    return false;
}

function _spClearManualColHides(table) {
    if (!table) return;
    Array.prototype.forEach.call(table.querySelectorAll('.sp-col-hidden'), function (cell) {
        cell.classList.remove('sp-col-hidden');
        cell.style.display = '';
    });
}

function _spSetTableColVisible(table, index, visible) {
    visible = !!visible;
    if (_spTableHasDataTables(table)) {
        var api = $(table).DataTable();
        if (api.column(index).visible() !== visible) {
            api.column(index).visible(visible, false);
        }
        return;
    }
    Array.prototype.forEach.call(table.rows, function (tr) {
        if (_spRowSkipsColPrefs(tr)) return;
        var cell = tr.cells[index];
        if (!cell || cell.colSpan > 1) return;
        cell.classList.toggle('sp-col-hidden', !visible);
        cell.style.display = visible ? '' : 'none';
    });
}

/**
 * Reaplica preferencias de columnas (p.ej. tras carga lazy o init DataTables).
 * Si la tabla ya es DataTable, usa column().visible() para no desalinear header/body.
 */
function reapplyTableColumnPrefs(table) {
    if (!table || !table.id) return;
    var thead = table.tHead;
    if (!thead || !thead.rows.length) return;
    var headerCells = thead.rows[0].cells || [];
    if (!headerCells.length) return;

    var stored = {};
    try {
        stored = JSON.parse(localStorage.getItem(_spColPrefsKey(table.id)) || '{}') || {};
    } catch (e) {
        stored = {};
    }

    var usingDt = _spTableHasDataTables(table);
    if (usingDt) {
        _spClearManualColHides(table);
    }

    var changedDt = false;
    Array.prototype.forEach.call(headerCells, function (th, index) {
        if (th.classList.contains('col-check') || th.classList.contains('no-col-prefs')) return;
        var locked = th.classList.contains('no-col-hide') || th.classList.contains('col-identity');
        var labelEl = th.querySelector('.sortable-label');
        var label = ((labelEl ? labelEl.textContent : th.textContent) || '').replace(/\s+/g, ' ').trim();
        var key = th.getAttribute('data-col-key') || _spColPrefsSlug(label, index);
        var visible = locked ? true : stored[key] !== false;
        if (usingDt) {
            var api = $(table).DataTable();
            if (api.column(index).visible() !== visible) {
                api.column(index).visible(visible, false);
                changedDt = true;
            }
        } else {
            _spSetTableColVisible(table, index, visible);
        }
    });
    if (usingDt && changedDt) {
        try {
            $(table).DataTable().columns.adjust().draw(false);
        } catch (e2) { /* ignore */ }
    }
}
window.reapplyTableColumnPrefs = reapplyTableColumnPrefs;

function setupTableColumnPrefs(table) {
    if (!table || !table.id || table.dataset.colPrefsReady === '1') return;
    var thead = table.tHead;
    if (!thead || !thead.rows.length) return;
    var headerCells = Array.prototype.slice.call(thead.rows[0].cells || []);
    if (headerCells.length < 2) return;

    var host = table.closest(
        '.admin-table-scroll, .audit-table-wrap, .aus-table-wrap, ' +
        '.sync-preview-table-wrap, .sync-log-table-wrap, .ratings-table-wrap, .admin-panel-flush'
    );
    if (!host) return;

    var cols = [];
    headerCells.forEach(function (th, index) {
        if (th.classList.contains('col-check') || th.classList.contains('no-col-prefs')) return;
        var labelEl = th.querySelector('.sortable-label');
        var label = ((labelEl ? labelEl.textContent : th.textContent) || '').replace(/\s+/g, ' ').trim();
        if (!label) return;
        var key = th.getAttribute('data-col-key') || _spColPrefsSlug(label, index);
        var locked = th.classList.contains('no-col-hide') || th.classList.contains('col-identity');
        cols.push({ index: index, key: key, label: label, locked: locked });
    });
    if (cols.length < 2) return;

    table.dataset.colPrefsReady = '1';

    var stored = {};
    try {
        stored = JSON.parse(localStorage.getItem(_spColPrefsKey(table.id)) || '{}') || {};
    } catch (e) {
        stored = {};
    }

    var wrap = document.createElement('div');
    wrap.className = 'sp-col-prefs';
    wrap.innerHTML =
        '<button type="button" class="sp-col-prefs-btn" aria-haspopup="true" aria-expanded="false" ' +
        'title="' + t('Columnas visibles') + '" aria-label="' + t('Columnas visibles') + '">' +
        '<i class="fas fa-cog" aria-hidden="true"></i></button>';

    var btn = wrap.querySelector('.sp-col-prefs-btn');
    // Menú en body: evita overflow:hidden de cabeceras / wraps de auditoría
    var menu = document.createElement('div');
    menu.className = 'sp-col-prefs-menu';
    menu.setAttribute('hidden', '');
    menu.setAttribute('role', 'menu');
    document.body.appendChild(menu);

    function closeMenu() {
        menu.setAttribute('hidden', '');
        btn.setAttribute('aria-expanded', 'false');
    }

    function positionMenu() {
        menu.style.position = 'fixed';
        menu.style.visibility = 'hidden';
        menu.style.width = 'max-content';
        menu.style.minWidth = '10.5rem';
        menu.style.maxWidth = '16rem';
        menu.style.left = '-9999px';
        menu.style.top = '0';
        menu.style.right = 'auto';
        menu.style.zIndex = '10050';

        var menuW = menu.offsetWidth || 168;
        var menuH = menu.offsetHeight || 120;
        var rect = btn.getBoundingClientRect();
        var left = rect.right - menuW;
        if (left + menuW > window.innerWidth - 8) {
            left = window.innerWidth - menuW - 8;
        }
        if (left < 8) left = 8;
        var top = rect.bottom + 4;
        if (top + menuH > window.innerHeight - 8 && rect.top > menuH + 8) {
            top = Math.max(8, rect.top - menuH - 4);
        }
        menu.style.left = left + 'px';
        menu.style.top = top + 'px';
        menu.style.visibility = 'visible';
    }

    cols.forEach(function (col) {
        var visible = stored[col.key] !== false;
        if (col.locked) visible = true;
        _spSetTableColVisible(table, col.index, visible);

        var row = document.createElement('label');
        row.className = 'sp-col-prefs-item' + (col.locked ? ' is-locked' : '');
        row.setAttribute('role', 'menuitemcheckbox');
        var input = document.createElement('input');
        input.type = 'checkbox';
        input.checked = visible;
        input.disabled = !!col.locked;
        input.dataset.colKey = col.key;
        input.dataset.colIndex = String(col.index);
        var span = document.createElement('span');
        span.textContent = col.label;
        row.appendChild(input);
        row.appendChild(span);
        menu.appendChild(row);

        if (!col.locked) {
            input.addEventListener('change', function () {
                var on = !!input.checked;
                var stillOn = Array.prototype.some.call(
                    menu.querySelectorAll('input[type=checkbox]'),
                    function (el) { return el.checked; }
                );
                if (!stillOn) {
                    input.checked = true;
                    return;
                }
                _spSetTableColVisible(table, col.index, on);
                if (_spTableHasDataTables(table)) {
                    try {
                        $(table).DataTable().columns.adjust().draw(false);
                    } catch (eAdj) { /* ignore */ }
                }
                try {
                    var cur = JSON.parse(localStorage.getItem(_spColPrefsKey(table.id)) || '{}') || {};
                    cur[col.key] = on;
                    localStorage.setItem(_spColPrefsKey(table.id), JSON.stringify(cur));
                } catch (err) { /* ignore */ }
            });
        }
    });

    btn.addEventListener('click', function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        var open = menu.hasAttribute('hidden');
        document.querySelectorAll('.sp-col-prefs-menu').forEach(function (m) {
            if (m !== menu) m.setAttribute('hidden', '');
        });
        document.querySelectorAll('.sp-col-prefs-btn').forEach(function (b) {
            if (b !== btn) b.setAttribute('aria-expanded', 'false');
        });
        if (open) {
            menu.removeAttribute('hidden');
            btn.setAttribute('aria-expanded', 'true');
            requestAnimationFrame(function () {
                positionMenu();
            });
        } else {
            closeMenu();
        }
    });

    wrap.addEventListener('click', function (ev) { ev.stopPropagation(); });
    wrap.addEventListener('mousedown', function (ev) { ev.stopPropagation(); });
    menu.addEventListener('click', function (ev) { ev.stopPropagation(); });

    var lastTh = headerCells[headerCells.length - 1];
    lastTh.classList.add('sp-col-prefs-host');
    lastTh.appendChild(wrap);

    // Cerrar al hacer scroll en el wrap (posición fixed se descoloca)
    host.addEventListener('scroll', closeMenu, { passive: true });
    window.addEventListener('resize', closeMenu);
}

function initTableColumnPrefs() {
    document.querySelectorAll(
        '.admin-table-scroll > table[id], .audit-table-wrap > table[id], .aus-table-wrap > table[id], ' +
        '.sync-preview-table-wrap > table[id], .sync-log-table-wrap > table[id], .ratings-table-wrap > table[id]'
    ).forEach(setupTableColumnPrefs);

    if (document.documentElement.dataset.spColPrefsDocBound === '1') return;
    document.documentElement.dataset.spColPrefsDocBound = '1';
    document.addEventListener('click', function (ev) {
        if (ev.target.closest('.sp-col-prefs, .sp-col-prefs-menu')) return;
        document.querySelectorAll('.sp-col-prefs-menu').forEach(function (m) {
            m.setAttribute('hidden', '');
        });
        document.querySelectorAll('.sp-col-prefs-btn').forEach(function (b) {
            b.setAttribute('aria-expanded', 'false');
        });
    });
}

document.addEventListener('DOMContentLoaded', function () {
    captureAllAdminTables();
    initMobileTableSearch();
    initTableColumnPrefs();
});

// =========================================================================
// SweetAlert2 — estética admin compartida
// =========================================================================
window.adminSwalDefaults = function(overrides = {}) {
    const scrollX = window.scrollX || window.pageXOffset || 0;
    const scrollY = window.scrollY || window.pageYOffset || 0;
    const restoreScroll = function () {
        window.scrollTo(scrollX, scrollY);
    };
    const userDidOpen = overrides.didOpen;
    const userDidClose = overrides.didClose;
    const userWillClose = overrides.willClose;
    const rest = Object.assign({}, overrides);
    delete rest.didOpen;
    delete rest.didClose;
    delete rest.willClose;

    const base = {
        confirmButtonText: t('Aceptar'),
        cancelButtonText: t('Cancelar'),
        denyButtonText: t('No'),
        heightAuto: false,
        scrollbarPadding: false,
        customClass: {
            popup: 'admin-swal-popup',
            title: 'admin-swal-title',
            htmlContainer: 'admin-swal-html',
            confirmButton: 'admin-swal-btn admin-swal-btn-primary',
            denyButton: 'admin-swal-btn admin-swal-btn-warning',
            cancelButton: 'admin-swal-btn admin-swal-btn-ghost',
            actions: 'admin-swal-actions',
        },
        buttonsStyling: false,
        didOpen: function (el) {
            restoreScroll();
            if (typeof userDidOpen === 'function') userDidOpen(el);
        },
        willClose: function (el) {
            restoreScroll();
            if (typeof userWillClose === 'function') userWillClose(el);
        },
        didClose: function () {
            restoreScroll();
            requestAnimationFrame(restoreScroll);
            if (typeof userDidClose === 'function') userDidClose();
        },
    };
    if (rest.customClass) {
        base.customClass = Object.assign({}, base.customClass, rest.customClass);
        delete rest.customClass;
    }
    return Object.assign(base, rest);
};

window.adminSwal = function (options) {
    if (typeof Swal === 'undefined') return Promise.resolve();
    return Swal.fire(window.adminSwalDefaults(options || {}));
};

// =========================================================================
// GESTIÓN GLOBAL DE CONFLICTOS DE ASIGNACIÓN
// =========================================================================
window.resolverConflictoAsignacion = function(data, payload, onRetryCallback, onCancelCallback) {
    const esc = (v) => String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    // Garantiza que la pantalla se entera de la cancelación aunque se cierre con
    // la X, Escape o clic fuera (antes el planificador dejaba el bloque movido).
    let resuelto = false;
    const retry = (mode) => {
        resuelto = true; Swal.close();
        payload.overwrite_mode = mode; payload.conflict_resolved = true;
        onRetryCallback(payload);
    };
    const cancel = () => {
        if (resuelto) return;
        resuelto = true;
        if (onCancelCallback) onCancelCallback();
    };
    let detailsHtml = '<ul>';
    // Ausencias: leave_dates (no conflict_details por obra)
    if (data.conflict_type === 'leave' && Array.isArray(data.leave_dates) && data.leave_dates.length) {
        const days = data.leave_dates.map((iso) => {
            const parts = String(iso).split('-');
            if (parts.length === 3) return `${parts[2]}/${parts[1]}`;
            return iso;
        });
        const daysText = days.length > 10
            ? `${days.slice(0, 10).join(', ')}... (+${days.length - 10})`
            : days.join(', ');
        detailsHtml += `<li><b>${t('Ausencia aprobada')}</b>: ${daysText}</li>`;
    } else if (data.conflict_details && typeof data.conflict_details === 'object') {
        for (const [obraName, days] of Object.entries(data.conflict_details)) {
            if (!Array.isArray(days) || !days.length) continue;
            let daysText = days.length > 6 ? `${days.slice(0, 6).join(', ')}... (+${days.length - 6})` : days.join(', ');
            detailsHtml += `<li><b>${esc(obraName)}</b>: ${esc(daysText)}</li>`;
        }
    }
    detailsHtml += '</ul>';

    // Ausencia aprobada: bloqueo duro — no ofrecer sobrescribir/pluriempleo.
    if (data.conflict_type === 'leave') {
        Swal.fire(window.adminSwalDefaults({
            title: t('Trabajador de ausencia'),
            icon: 'info',
            width: '34em',
            showConfirmButton: true,
            confirmButtonText: t('Entendido'),
            html: `
                <p class="mb-2">${esc(data.message || t('No se puede asignar: hay una ausencia aprobada en esas fechas.'))}</p>
                <div class="admin-swal-conflict-box">
                    <p class="mb-1 font-weight-bold" style="font-size:0.78rem;color:#334155;">${t('Días afectados')}</p>
                    ${detailsHtml}
                </div>
                <p class="text-muted mb-0" style="font-size:0.85rem;">
                    ${t('Gestiona la ausencia en Ausencias o elige otro trabajador / otras fechas.')}
                </p>
            `,
        })).then(cancel);
        return;
    }

    let config = window.adminSwalDefaults({
        title: data.conflict_type === 'custody_partial' ? t('Custodia Parcial Detectada') : t('Conflicto de Asignación'),
        icon: 'warning',
        width: '34em',
        showConfirmButton: false,
        showCancelButton: false,
        showDenyButton: false,
        html: `
            ${data.hint_html || ''}
            <p class="mb-2">${esc(data.message || '')}</p>
            <div class="admin-swal-conflict-box">
                <p class="mb-1 font-weight-bold" style="font-size:0.78rem;color:#334155;">${t('Detalle de los días en conflicto')}</p>
                ${detailsHtml}
            </div>
            <p class="font-weight-bold mb-1" style="font-size:0.78rem;color:#334155;">${t('¿Cómo deseas proceder?')}</p>
            <div id="swal-custom-buttons-global" class="d-flex flex-column w-100"></div>
        `,
        didOpen: () => {
            const container = Swal.getPopup().querySelector('#swal-custom-buttons-global');
            if (data.conflict_type === 'custody_partial') {
                container.innerHTML = `
                    <button type="button" class="admin-swal-btn admin-swal-btn-info" id="btn-todo"><i class="fas fa-paper-plane"></i> ${t('Todo (Asignar + Solicitar)')}</button>
                    <button type="button" class="admin-swal-btn admin-swal-btn-primary" id="btn-solo"><i class="fas fa-shield-alt"></i> ${t('Solo mis días (Ignorar conflicto)')}</button>
                    <button type="button" class="admin-swal-btn admin-swal-btn-ghost" id="btn-cancel">${t('Cancelar acción')}</button>
                `;
                container.querySelector('#btn-todo').onclick = () => retry('assign_and_request');
                container.querySelector('#btn-solo').onclick = () => retry('only_custody');
            } else {
                container.innerHTML = `
                    <button type="button" class="admin-swal-btn admin-swal-btn-danger" id="btn-over"><i class="fas fa-eraser"></i> ${t('Sobrescribir (Quitar de otras obras)')}</button>
                    <button type="button" class="admin-swal-btn admin-swal-btn-warning" id="btn-pluri"><i class="fas fa-layer-group"></i> ${t('Pluriempleo (Mantener en ambas)')}</button>
                    <button type="button" class="admin-swal-btn admin-swal-btn-primary" id="btn-free"><i class="fas fa-calendar-check"></i> ${t('Asignar solo días libres')}</button>
                    <button type="button" class="admin-swal-btn admin-swal-btn-ghost" id="btn-cancel">${t('Cancelar acción')}</button>
                `;
                container.querySelector('#btn-over').onclick = () => retry('overwrite');
                container.querySelector('#btn-pluri').onclick = () => retry('keep_both');
                container.querySelector('#btn-free').onclick = () => retry('only_free');
            }
            container.querySelector('#btn-cancel').onclick = () => { Swal.close(); cancel(); };
        }
    });
    Swal.fire(config).then(cancel);
};

/**
 * Navegación «atrás» contextual: enlaces a fichas llevan ?back=origen.
 */
window.SP_navBack = {
    current: function () {
        return window.location.pathname + window.location.search + window.location.hash;
    },
    withBack: function (href) {
        if (!href || href.charAt(0) === '#' || /^javascript:/i.test(href)) return href;
        try {
            var u = new URL(href, window.location.origin);
            if (u.origin !== window.location.origin) return href;
            if (u.searchParams.has('back')) return href;
            u.searchParams.set('back', this.current());
            return u.pathname + u.search + u.hash;
        } catch (e) {
            return href;
        }
    },
};

var _SP_DRILL_PATH_RE = /^\/admin\/(worker_panel|edit_operario|obra_panel|company_panel|vehicle_panel|edit_obra|create_user|create_obra|vehiculos\/|worker\/)/;

function initAdminNavBack() {
    document.addEventListener('click', function (ev) {
        if (ev.defaultPrevented || ev.button !== 0) return;
        if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
        var a = ev.target.closest('a[href]');
        if (!a || (a.target && a.target !== '_self')) return;
        var href = a.getAttribute('href') || '';
        if (!href || href.charAt(0) === '#' || /^javascript:/i.test(href)) return;
        var path;
        try {
            path = new URL(href, window.location.origin).pathname;
        } catch (e) { return; }
        if (!_SP_DRILL_PATH_RE.test(path)) return;
        if (href.indexOf('back=') !== -1) return;
        var next = window.SP_navBack.withBack(href);
        if (next === href) return;
        ev.preventDefault();
        if (window.SP_pageLoading) window.SP_pageLoading.show();
        window.location.href = next;
    }, true);
}

/**
 * Filas de tabla clicables (navegan a data-row-href o data-href en <tr>).
 * Ignora clics en enlaces, botones, inputs y columna de checkbox.
 */
function initClickableTableRows(tableId) {
    var table = document.getElementById(tableId);
    if (!table) return;
    table.querySelectorAll('tbody tr[data-row-href], tbody tr[data-href]').forEach(function(row) {
        row.classList.add('table-row-clickable');
        row.setAttribute('tabindex', '0');
        row.setAttribute('role', 'link');
        function go() {
            var href = row.getAttribute('data-row-href') || row.getAttribute('data-href');
            if (href && window.SP_navBack) href = window.SP_navBack.withBack(href);
            if (href) window.location.href = href;
        }
        row.addEventListener('click', function(e) {
            if (e.target.closest('a, button, input, select, textarea, label, .btn-table-action, .col-check, .table-actions, .row-actions, .jefe-trigger, .no-row-nav')) {
                return;
            }
            go();
        });
        row.addEventListener('keydown', function(e) {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                go();
            }
        });
    });
}

window.SPInerciaPref = {
    get: function (key, defaultOn) {
        try {
            var v = localStorage.getItem('sp.inercia.' + key);
            if (v === null || v === undefined) return !!defaultOn;
            return v === '1';
        } catch (e) {
            return !!defaultOn;
        }
    },
    set: function (key, on) {
        try { localStorage.setItem('sp.inercia.' + key, on ? '1' : '0'); } catch (e) { /* ignore */ }
        return !!on;
    },
};

document.addEventListener('DOMContentLoaded', function () {
    initAdminNavBack();
});
/*
 * v2.0 — Confirmación unificada (sustituye al confirm() nativo del navegador).
 * Uso en HTML: onsubmit="return spConfirm(this, '¿Seguro?')" o en onclick.
 * Mismo comportamiento: si se cancela, no pasa nada; si se acepta, continúa.
 */
window.spConfirm = function (el, mensaje, opciones) {
    if (el && el.dataset && el.dataset.spConfirmOk === '1') {
        delete el.dataset.spConfirmOk;
        return true;
    }
    if (typeof Swal === 'undefined') {
        return window.confirm(mensaje);
    }
    var tt = window.SP_T || function (k) { return k; };
    var peligro = /eliminar|borrar|desactivar|denegar|quitar|rechazar/i.test(String(mensaje || ''));
    Swal.fire(Object.assign({
        text: mensaje,
        icon: peligro ? 'warning' : 'question',
        showCancelButton: true,
        confirmButtonText: tt('Sí, continuar'),
        cancelButtonText: tt('Cancelar'),
        confirmButtonColor: peligro ? '#dc2626' : '#16a34a',
        reverseButtons: true,
        focusCancel: peligro
    }, opciones || {})).then(function (r) {
        if (!r.isConfirmed || !el) return;
        el.dataset.spConfirmOk = '1';
        if (el.tagName === 'FORM') {
            if (typeof el.requestSubmit === 'function') el.requestSubmit();
            else { delete el.dataset.spConfirmOk; el.submit(); }
        } else {
            el.click();
        }
    });
    return false;
};

/* v2.0 — Avisos flash: colocar bajo los banners superiores y autocerrar los de éxito/info. */
(function () {
    function colocar() {
        var stack = document.getElementById('spFlashStack');
        if (!stack) return;
        var top = 12;
        document.querySelectorAll('[data-impersonation-banner], [data-demo-banner]').forEach(function (b) {
            var r = b.getBoundingClientRect();
            if (r.height && r.bottom > 0) top = Math.max(top, r.bottom + 8);
        });
        stack.style.top = top + 'px';
    }
    function autocerrar() {
        document.querySelectorAll('#spFlashStack .sp-flash').forEach(function (el) {
            var cat = el.getAttribute('data-flash-cat') || '';
            if (cat === 'danger' || cat === 'error') return;
            var ms = cat === 'warning' ? 9000 : 5000;
            setTimeout(function () {
                el.classList.add('sp-flash--out');
                setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 300);
            }, ms);
        });
    }
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', function () { colocar(); autocerrar(); });
    } else { colocar(); autocerrar(); }
    window.addEventListener('resize', colocar);
})();

/* v2.0 — Al cerrar sesión se borran los ficheros pendientes de subir guardados en el navegador. */
document.addEventListener('click', function (ev) {
    var a = ev.target && ev.target.closest && ev.target.closest('a[href*="/auth/logout"]');
    if (!a) return;
    try { if (window.indexedDB) window.indexedDB.deleteDatabase('signaplan-doc-pending'); } catch (e) { /* ignore */ }
}, true);

/* v2.0 — Celdas vacías («—») en tablas: en móvil se pintan como tarjetas y
   cada guion ocupaba sitio. Se marcan para ocultarlas solo en móvil (CSS). */
(function () {
    var VACIO = /^[\s—–\-·]*$/;
    function marcar(root) {
        var celdas = (root || document).querySelectorAll('table.admin-data-table tbody td, table.table-audit tbody td');
        for (var i = 0; i < celdas.length; i++) {
            var td = celdas[i];
            if (td.hasAttribute('colspan') || td.querySelector('input, button, select, img, svg, i.fas, i.far')) continue;
            td.classList.toggle('is-empty-cell', VACIO.test(td.textContent || ''));
        }
    }
    window.spMarcarCeldasVacias = marcar;
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function () { marcar(); });
    else marcar();
})();

/* v2.0 — Indicadores de listado que filtran la tabla (clic de nuevo = quitar filtro).
   <a class="list-kpi" data-kpi-table="obrasTable" data-kpi-col="5" data-kpi-value="En curso"> */
document.addEventListener('click', function (ev) {
    var k = ev.target.closest && ev.target.closest('[data-kpi-table][data-kpi-col]');
    if (!k) return;
    ev.preventDefault();
    var table = document.getElementById(k.getAttribute('data-kpi-table'));
    if (!table) return;
    var col = parseInt(k.getAttribute('data-kpi-col'), 10);
    var activo = k.classList.contains('is-active');
    document.querySelectorAll('[data-kpi-table="' + table.id + '"]').forEach(function (x) { x.classList.remove('is-active'); });
    var inputs = table.querySelectorAll('thead .filter-row th');
    inputs.forEach(function (th) { var i = th.querySelector('input.table-filter-input'); if (i) i.value = ''; });
    var valor = activo ? '' : (k.getAttribute('data-kpi-value') || '');
    var th = inputs[col];
    var inp = th && th.querySelector('input.table-filter-input');
    if (inp) inp.value = valor;
    if (typeof filterTable === 'function') filterTable(table.id, col, valor);
    if (!activo) k.classList.add('is-active');
});
