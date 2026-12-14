"""Synthetic wishlist HTML shaped like Amazon's markup (no real account data)."""


def item(item_id, asin, title, price, image="https://m.media-amazon.com/images/I/example.jpg"):
    return (
        '<li data-id="TESTLIST01" data-itemId="%s" data-price="%s" class="g-item-sortable">'
        '<div data-reposition-action-params=\'{"itemExternalId":"ASIN:%s|A1RKKUPIHCS9HS"}\'></div>'
        '<a id="itemName_%s" class="a-link-normal" title="%s" href="/dp/%s">x</a>'
        '<div id="itemImage_%s"><a href="/dp/%s"><img alt="" src="%s"></a></div>'
        '</li>' % (item_id, price, asin, item_id, title, asin, item_id, asin, image))


def page(items, name="Test list", show_more=None, end=False):
    more = '<input type="hidden" name="showMoreUrl" value="%s">' % show_more if show_more else ""
    marker = '<div id="endOfListMarker"></div>' if end else ""
    return ('<html><body><span id="profile-list-name" class="a-size-extra-large">%s</span><ul>%s</ul>%s%s'
            '</body></html>' % (name, "".join(items), more, marker))
