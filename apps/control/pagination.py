"""Shared pagination for management console lists."""

from django.core.paginator import Paginator
from django.http import QueryDict


PAGE_SIZES = (10, 25, 50, 100)
MAX_SEARCH_LENGTH = 120
_PAGE_SIZE_VALUES = {str(size): size for size in PAGE_SIZES}


def _filter_values(source, search_param, filters):
    if search_param:
        value = str(source.get(search_param) or '').strip()[:MAX_SEARCH_LENGTH].rstrip()
        if value:
            yield search_param, value
    for name, _, choices in filters:
        value = source.get(name)
        if value and any(str(option) == str(value) for option, _ in choices):
            yield name, str(value)


def table_query(request, *, search_param=None, filters=(), preserve=()):
    """Read declared search and select filters, plus explicitly allowed query fields."""
    query = QueryDict(mutable=True)
    filter_names = {name for name, _, _ in filters}
    for name in preserve:
        if name in request.GET and name != search_param and name not in filter_names:
            query.setlist(name, request.GET.getlist(name))
    for name, value in _filter_values(request.GET, search_param, filters):
        query[name] = value
    return query


def _copy_query(query):
    if isinstance(query, QueryDict):
        return query.copy()
    result = QueryDict(mutable=True)
    for name, value in (query or {}).items():
        result.setlist(name, value if isinstance(value, (list, tuple)) else [value])
    return result


def _form_fields(query):
    return [(name, value) for name, values in query.lists() for value in values]


def paginate(request, rows, *, page_param='page', per_page_param='per_page', query=None, path=None,
             search_param=None, search_placeholder='', filters=()):
    """Paginate filtered rows and build GET controls using the allowed query."""
    size = _PAGE_SIZE_VALUES.get(request.GET.get(per_page_param), PAGE_SIZES[0])
    paginator = Paginator(rows, size)
    page = paginator.get_page(request.GET.get(page_param))
    page.size_param = per_page_param
    page.size_options = PAGE_SIZES if paginator.count > PAGE_SIZES[0] else ()
    if query is None:
        query = (table_query(request, search_param=search_param, filters=filters)
                 if search_param or filters else request.GET.copy())
    else:
        query = _copy_query(query)
    query.pop(page_param, None)
    query.pop(per_page_param, None)
    page.form_path = path if path is not None else request.path
    form_values = dict(_filter_values(query, search_param, filters))
    fixed_query = query.copy()
    for name in (search_param, *(name for name, _, _ in filters)):
        if name:
            fixed_query.pop(name, None)
            query.pop(name, None)
    query.update(form_values)
    page.query_fields = _form_fields(query)
    if per_page_param in request.GET:
        query[per_page_param] = size
        fixed_query[per_page_param] = size
    page.search_param = search_param
    page.search_value = form_values.get(search_param, '')
    page.search_placeholder = search_placeholder
    page.search_max_length = MAX_SEARCH_LENGTH
    page.table_filters = [(name, label, [(str(option), caption) for option, caption in choices if option != ''],
                           form_values.get(name, '')) for name, label, choices in filters]
    page.table_query_fields = _form_fields(fixed_query)
    page.table_clear_url = ''
    if form_values:
        query_string = fixed_query.urlencode()
        page.table_clear_url = f'{page.form_path}?{query_string}' if query_string else page.form_path

    def page_url(number):
        query[page_param] = number
        return (path or '') + '?' + query.urlencode()

    page.previous_url = page_url(page.previous_page_number()) if page.has_previous() else ''
    page.next_url = page_url(page.next_page_number()) if page.has_next() else ''
    page.page_links = [
        (number, page_url(number)) if isinstance(number, int) else (None, '')
        for number in paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)
    ] if page.has_other_pages() else []
    return page
