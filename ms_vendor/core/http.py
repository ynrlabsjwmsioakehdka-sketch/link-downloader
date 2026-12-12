"""HTTP metadata requests only. Use the native task for media transfers."""

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
              'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36')
TIMEOUT = (5, 12)


def metadata_session():
    session = requests.Session()
    session.headers.update({'User-Agent': USER_AGENT, 'Accept-Language': 'zh-CN,zh;q=0.9'})
    # Only idempotent lookup endpoints use this session. Do not retry access
    # denials, authentication prompts, throttling or long Retry-After delays.
    retry = Retry(total=1, allowed_methods={'GET', 'HEAD', 'POST'},
                  status_forcelist=(502, 503, 504), respect_retry_after_header=False,
                  raise_on_status=False)
    for scheme in ('https://', 'http://'):
        session.mount(scheme, HTTPAdapter(max_retries=retry))
    return session


def configure_proxy(session, options):
    proxy = str((options or {}).get('proxy') or '').strip()
    if proxy:
        session.proxies.update(http=proxy, https=proxy)
    else:
        session.proxies.clear()
