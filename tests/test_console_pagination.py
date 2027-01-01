from urllib.parse import parse_qs, urlsplit

from django.core.paginator import Page
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase

from apps.control.pagination import MAX_SEARCH_LENGTH, paginate, table_query


class ConsolePaginationTests(SimpleTestCase):
    def test_default_size_and_elided_links_preserve_repeated_filters(self):
        request = RequestFactory().get('/console/table/?tag=a%26b&tag=c&page=10')
        page = paginate(request, list(range(210)))
        self.assertIsInstance(page, Page)
        self.assertEqual(page.paginator.per_page, 10)
        self.assertEqual(page.object_list, list(range(90, 100)))
        self.assertEqual([number for number, _ in page.page_links], [1, None, 9, 10, 11, None, 21])
        self.assertEqual(parse_qs(urlsplit(page.previous_url).query), {'tag': ['a&b', 'c'], 'page': ['9']})
        self.assertEqual(request.GET.getlist('tag'), ['a&b', 'c'])

    def test_multiple_tables_keep_independent_filters_and_reset_only_their_page(self):
        request = RequestFactory().get('/console/action/?dates_page=2&dates_per_page=25&page=3&ignored=secret')
        page = paginate(request, list(range(60)), page_param='dates_page', per_page_param='dates_per_page',
                        query={'realm': 'research', 'page': 3}, path='/console/table/')
        self.assertEqual((page.number, page.paginator.per_page), (2, 25))
        self.assertEqual(page.form_path, '/console/table/')
        self.assertEqual(page.query_fields, [('realm', 'research'), ('page', 3)])
        self.assertEqual(parse_qs(urlsplit(page.next_url).query), {
            'realm': ['research'], 'page': ['3'], 'dates_page': ['3'], 'dates_per_page': ['25'],
        })
        markup = render_to_string('control/pagination.html', {'page': page}, request=request)
        self.assertIn('action="/console/table/"', markup)
        self.assertIn('name="dates_per_page"', markup)
        self.assertNotIn('name="dates_page"', markup)
        self.assertNotIn('secret', markup)

    def test_invalid_size_uses_default_and_small_lists_omit_the_controls(self):
        request = RequestFactory().get('/console/table/?per_page=999999&page=invalid')
        page = paginate(request, list(range(10)))
        self.assertEqual((page.number, page.paginator.per_page), (1, 10))
        markup = render_to_string('control/pagination.html', {'page': page}, request=request)
        self.assertIn('pagination-count', markup)
        self.assertNotIn('pagination-links', markup)
        self.assertNotIn('pagination-sizes', markup)
        self.assertEqual(render_to_string('control/pagination.html', {'page': paginate(request, [])}).strip(), '')

    def test_table_query_accepts_only_declared_filters_and_preserved_values(self):
        filters = (('status', 'Status', (('open', 'Open'), ('closed', 'Closed'))),)
        request = RequestFactory().get('/console/table/', {
            'q': '  ' + 'x' * (MAX_SEARCH_LENGTH + 5), 'status': 'unknown', 'tag': ['a', 'b'], 'unused': 'secret',
        })
        query = table_query(request, search_param='q', filters=filters, preserve=('tag', 'status'))
        self.assertEqual(dict(query.lists()), {'q': ['x' * MAX_SEARCH_LENGTH], 'tag': ['a', 'b']})
        page = paginate(request, list(range(15)), search_param='q', filters=filters)
        self.assertEqual(parse_qs(urlsplit(page.next_url).query), {'q': ['x' * MAX_SEARCH_LENGTH], 'page': ['2']})

    def test_toolbar_uses_filtered_values_and_clears_only_its_own_table(self):
        filters = (('dates_status', 'Status', (('open', 'Open'), ('closed', 'Closed'))),)
        request = RequestFactory().get('/console/table/', {
            'dates_q': 'untrusted', 'dates_status': 'closed', 'dates_page': 2, 'dates_per_page': 25, 'page': 3,
        })
        page = paginate(request, list(range(60)), page_param='dates_page', per_page_param='dates_per_page',
                        search_param='dates_q', filters=filters,
                        query={'dates_q': '<known>', 'dates_status': 'open', 'realm': 'research', 'page': 3})
        self.assertEqual(page.table_query_fields, [('realm', 'research'), ('page', 3), ('dates_per_page', 25)])
        self.assertEqual(parse_qs(urlsplit(page.table_clear_url).query), {
            'realm': ['research'], 'page': ['3'], 'dates_per_page': ['25'],
        })
        controls = render_to_string('control/table_start.html', {'page': page}, request=request)
        toolbar, pagination = controls.split('class="pagination pagination-top"')
        self.assertIn('value="&lt;known&gt;"', toolbar)
        self.assertIn('<option value="open" selected>', toolbar)
        self.assertNotIn('name="dates_page"', toolbar)
        self.assertNotIn('untrusted', toolbar)
        self.assertIn('name="dates_status"', pagination)

    def test_table_wraps_both_paginators_without_duplicate_ids(self):
        request = RequestFactory().get('/console/table/')
        page = paginate(request, list(range(20)))
        template = Template("{% include 'control/table_start.html' with page=page %}"
                            "<div class='table-wrap'><table></table></div>"
                            "{% include 'control/table_end.html' with page=page %}")
        html = template.render(Context({'page': page, 'pagination_heading': 'table-heading'}))
        self.assertLess(html.index('pagination-top'), html.index('<table>'))
        self.assertGreater(html.index('pagination-bottom'), html.index('</table>'))
        self.assertEqual(html.count('aria-labelledby="table-heading"'), 2)
        self.assertNotIn(' id=', html)
        self.assertNotIn('data-table-toolbar', html)
        short = template.render(Context({'page': paginate(request, ['One'])}))
        self.assertEqual(short.count('pagination-count'), 1)
        self.assertNotIn('pagination-top', short)

    def test_no_results_keep_the_toolbar_and_clear_link_available(self):
        request = RequestFactory().get('/console/table/?q=does-not-match&per_page=25&page=3')
        page = paginate(request, [], search_param='q')
        markup = render_to_string('control/table_start.html', {'page': page})
        self.assertIn('data-table-toolbar', markup)
        self.assertIn('data-table-clear', markup)
        self.assertNotIn('pagination-top', markup)
        self.assertIn('name="per_page" value="25"', markup)
        self.assertEqual(page.table_clear_url, '/console/table/?per_page=25')
