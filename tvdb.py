"""Optional TheTVDB v4 series metadata, with explicit episode-order selection."""
import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import paths
from anidb import _read, _write
from metadata_plan import Error

BASE = 'https://api4.thetvdb.com/v4'
ORDERS = {'official':'Aired order','dvd':'DVD order','absolute':'Absolute order',
          'alternate':'Alternate order','regional':'Regional order','altdvd':'Alternate DVD order',
          'alttwo':'Alternate order 2'}
LOCK = threading.Lock()
TOKENS = {}
DAY = 86400


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward credentials or authorization to a redirect target.


def validate_settings(cfg):
    if cfg.get('tvdb_enabled') and not str(cfg.get('tvdb_api_key') or '').strip():
        raise Error('TheTVDB needs your API key. Some key types also require a subscriber PIN.')


def valid_id(value):
    value = str(value)
    if not re.fullmatch(r'[1-9][0-9]{0,9}',value):
        raise Error('Choose a valid TheTVDB series ID.')
    return value


class Client:
    def __init__(self,cfg,cache=None):
        if not cfg.get('tvdb_enabled'):
            raise Error('Enable TheTVDB in Settings → Names and lookups and enter your API key first.')
        validate_settings(cfg)
        self.key = str(cfg['tvdb_api_key']).strip()
        self.pin = str(cfg.get('tvdb_pin_secret') or '').strip()
        self.identity = hashlib.sha256(json.dumps([self.key,self.pin]).encode()).hexdigest()
        self.cache = (cache or paths.DATA_DIR / 'tvdb-cache') / self.identity[:16]

    def _request(self,path,token=None,body=None):
        headers = {'User-Agent':paths.USER_AGENT,'Accept':'application/json'}
        if token: headers['Authorization'] = 'Bearer '+token
        if body is not None: headers['Content-Type'] = 'application/json'
        request = urllib.request.Request(BASE+path,headers=headers,
            data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.build_opener(NoRedirect()).open(request,timeout=30) as response:
                data = response.read(16*1024*1024+1)
            if len(data)>16*1024*1024: raise Error('TheTVDB response is too large.')
            result = json.loads(data)
            if not isinstance(result,dict) or result.get('status')!='success':
                raise Error('TheTVDB could not return that entry. Check the selected series/order.')
            return result
        except urllib.error.HTTPError as exc:
            # Response bodies may echo credentials. Only expose our own messages.
            if exc.code==401:
                raise PermissionError('TheTVDB rejected the API key, subscriber PIN or session.') from None
            if exc.code==429:
                try: delay=max(60,min(DAY,int(exc.headers.get('Retry-After','60'))))
                except (TypeError,ValueError): delay=60
                _write(self.cache/'cooldown.json',{'until':time.time()+delay})
                raise Error('TheTVDB rate limit reached. Wait before trying again; cached metadata remains available.') from None
            raise Error(f'TheTVDB request failed (HTTP {exc.code}). Check access and try later.') from None
        except (OSError,ValueError) as exc:
            if isinstance(exc,Error): raise
            raise Error('Could not read TheTVDB metadata. Check your connection and try later.') from None

    def _token(self,refresh=False):
        entry=TOKENS.get(self.identity,{})
        if not refresh and entry.get('expires',0)>time.time(): return entry['token']
        body={'apikey':self.key}
        if self.pin: body['pin']=self.pin
        result=self._request('/login',body=body)
        token=(result.get('data') or {}).get('token')
        if not isinstance(token,str) or not token:
            raise Error('TheTVDB did not return a login token.')
        TOKENS[self.identity]={'token':token,'expires':time.time()+28*DAY}
        return token

    def get(self,path):
        target=self.cache/(hashlib.sha256(path.encode()).hexdigest()+'.json')
        with LOCK:
            cached=_read(target)
            if cached.get('data') is not None and time.time()-cached.get('time',0)<DAY:
                return cached['data']
            if _read(self.cache/'cooldown.json').get('until',0)>time.time():
                raise Error('TheTVDB requests are paused after a rate limit. Try later.')
            try:
                token=self._token()
                try: result=self._request(path,token=token)
                except PermissionError:
                    TOKENS.pop(self.identity,None)
                    result=self._request(path,token=self._token(refresh=True))
            except PermissionError:
                raise Error('TheTVDB rejected the credentials. Check your API key and any required subscriber PIN.') from None
            _write(target,{'time':time.time(),'data':result})
            return result

    def search(self,query):
        query=str(query).strip()
        if query.isdigit():
            data=self.details(valid_id(query))
            return [{'id':str(data['id']),'title':data['name'],'year':str(data.get('year') or '')}]
        if len(query)<2: raise Error('Enter at least two letters or a TheTVDB series ID.')
        rows=self.get('/search?'+urllib.parse.urlencode({'query':query,'type':'series','limit':20})).get('data') or []
        return [{'id':valid_id(row['tvdb_id']),'title':row.get('name') or '', 'year':str(row.get('year') or '')}
                for row in rows if row.get('tvdb_id') and row.get('type')=='series']

    def details(self,aid):
        aid=valid_id(aid)
        data=self.get('/series/'+aid+'/extended').get('data') or {}
        if str(data.get('id'))!=aid or not data.get('name'):
            raise Error('TheTVDB returned a different series or no title.')
        return data

    def orders(self,aid):
        data=self.details(aid)
        supported={row.get('type'):row.get('name') for row in data.get('seasonTypes') or []}
        # Some records advertise types only on their seasons.
        for season in data.get('seasons') or []:
            kind=season.get('type') or {}
            if isinstance(kind,dict): supported[kind.get('type')]=kind.get('name')
        return [{'id':key,'name':supported[key] or name} for key,name in ORDERS.items() if key in supported]

    def series(self,aid,order,season=1):
        aid=valid_id(aid)
        if order not in ORDERS or order not in {row['id'] for row in self.orders(aid)}:
            raise Error('That episode order is not advertised for this TheTVDB series. Choose an available order.')
        if isinstance(season,bool) or not re.fullmatch(r'(0|[1-9][0-9]{0,3})',str(season)):
            raise Error('Choose a whole season number from 0 to 9999.')
        season=int(season)
        detail=self.details(aid)
        episodes=[]; seen=set(); ids=set()
        for selected in ([season,0] if season else [0]):
            for page in range(100):
                path=f'/series/{aid}/episodes/{order}?'+urllib.parse.urlencode({'season':selected,'page':page})
                result=self.get(path)
                data=result.get('data') or {}
                if str((data.get('series') or {}).get('id'))!=aid:
                    raise Error('TheTVDB returned episodes for a different series.')
                rows=data.get('episodes') or []
                for ep in rows:
                    s,n=ep.get('seasonNumber'),ep.get('number')
                    eid=ep.get('id')
                    if (type(s) is not int or type(n) is not int or s!=selected or n<1 or not eid
                            or str(ep.get('seriesId'))!=aid or (s,n) in seen or eid in ids):
                        raise Error('TheTVDB returned ambiguous episode numbering. No mappings were applied.')
                    seen.add((s,n));ids.add(eid)
                    episodes.append({'provider':'tvdb','id':str(eid),'code':f'S{s:02d}E{n:02d}',
                        'season':s,'number':n,'title':ep.get('name') or '', 'air_date':ep.get('aired') or ''})
                if not (result.get('links') or {}).get('next'): break
                if not rows or page==99: raise Error('TheTVDB episode list could not be loaded completely. Try another season.')
        if not any(ep['season']==season for ep in episodes):
            raise Error('TheTVDB has no episodes for this season/order. Choose another season or order.')
        return {'provider':'tvdb','id':aid,'title':detail['name'],'year':str(detail.get('year') or (detail.get('firstAired') or '')[:4]),
                'order':order,'order_name':ORDERS[order],'season':season,'episodes':episodes}
