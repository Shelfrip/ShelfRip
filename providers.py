"""Review lookup priorities and explicit preferences for a named set of discs."""
import copy
import json
import re
import threading
import time
import unicodedata

import paths

PROVIDERS = ('tmdb','tvdb','anidb')
PROFILES = ('tv','anime','movie')
DEFAULTS = {'tv':'tmdb,tvdb,anidb','anime':'anidb,tvdb,tmdb','movie':'tmdb,anidb'}
LABELS = {'tmdb':'TMDB','tvdb':'TheTVDB','anidb':'AniDB'}
PREFERENCES = paths.DATA_DIR / 'provider_preferences.json'
LOCK = threading.Lock()


def priority(cfg,profile):
    if profile not in PROFILES: raise ValueError('Choose TV, anime or movies.')
    value=cfg.get('provider_priority_'+profile,DEFAULTS[profile])
    if not isinstance(value,str): raise ValueError('Provider priority must be a comma-separated list.')
    order=[s.strip().lower() for s in value.split(',') if s.strip()]
    if len(set(order))!=len(order) or any(p not in PROVIDERS for p in order):
        raise ValueError('Use each provider at most once: tmdb, tvdb, anidb.')
    if profile=='movie' and 'tvdb' in order:
        raise ValueError('TheTVDB currently supports TV series only; omit it from movie priority.')
    return order


def validate_settings(cfg):
    for profile in PROFILES: priority(cfg,profile)


def search(cfg,tmdb,query,profile,provider='auto'):
    if profile not in PROFILES: raise ValueError('Choose TV, anime or movies.')
    query=str(query).strip()
    if len(query)<2 and not query.isdigit(): raise ValueError('Enter a title or numeric provider ID.')
    if provider!='auto' and provider not in PROVIDERS: raise ValueError('Choose a supported metadata provider.')
    order=priority(cfg,profile) if provider=='auto' else [provider]
    attempts=[]
    for name in order:
        if not cfg.get(name+'_enabled',name=='tmdb'):
            attempts.append({'provider':name,'state':'disabled','message':'Disabled in Settings.'});continue
        if name=='tvdb' and profile=='movie':
            attempts.append({'provider':name,'state':'unsupported','message':'Series matching only.'});continue
        try:
            if name=='tmdb':
                if tmdb is None: raise ValueError('unconfigured')
                kind='movie' if profile=='movie' else 'tv'
                if query.isdigit():
                    item=tmdb.movie(int(query)) if kind=='movie' else tmdb.tv(int(query))
                    rows=[item] if item.get('id') else []
                else: rows=tmdb.search(kind,query)
                rows=[{'id':str(row['id']),'title':row.get('title') or row.get('name') or '',
                       'year':str(row.get('release_date') or row.get('first_air_date') or '')[:4]} for row in rows]
            elif name=='tvdb':
                import tvdb
                rows=tvdb.Client(cfg).search(query)
            else:
                import anidb
                rows=anidb.Client(cfg).search(query)
            rows=[{'provider':name,'id':str(row['id']),'title':row.get('title') or '',
                   'year':str(row.get('year') or '')} for row in rows[:20]
                  if re.fullmatch(r'[1-9][0-9]{0,9}',str(row.get('id') or ''))]
        except Exception:
            # Providers may include URLs, credentials or response bodies in exceptions.
            attempts.append({'provider':name,'state':'error','message':'Lookup failed. Check provider setup, access and availability.'})
            continue
        attempts.append({'provider':name,'state':'found' if rows else 'empty','message':f'{len(rows)} results.' if rows else 'No matches.'})
        if rows: return {'results':rows,'attempts':attempts}
    return {'results':[],'attempts':attempts}


def family(plan):
    import identify
    label=plan.get('disc_label') or ''
    title=identify.parse_label(label)['query'].strip()
    key=re.sub(r'[\W_]+',' ',unicodedata.normalize('NFKC',title).casefold()).strip()
    if key in ('','unknown','untitled','dvd','bluray','disc','disk'):
        return {'key':'','label':''}
    return {'key':key,'label':title}


def _read():
    if not PREFERENCES.exists(): return {}
    try:
        data=json.loads(PREFERENCES.read_text(encoding='utf-8'))
        if not isinstance(data,dict) or not isinstance(data.get('sets'),dict): raise ValueError()
        for key,row in data['sets'].items():
            if (not isinstance(row,dict) or row.get('key')!=key or row.get('provider') not in PROVIDERS
                    or row.get('profile') not in PROFILES or row.get('kind') not in ('tv','movie')
                    or any(not isinstance(row.get(field),str) for field in ('label','title','order'))
                    or not re.fullmatch(r'[1-9][0-9]{0,9}',str(row.get('id') or ''))): raise ValueError()
        return data['sets']
    except (OSError,ValueError):
        raise ValueError('Saved provider preferences could not be read. Restore the file before changing preferences.') from None


def _write(sets):
    PREFERENCES.parent.mkdir(parents=True,exist_ok=True)
    tmp=PREFERENCES.with_suffix('.tmp')
    tmp.write_text(json.dumps({'version':1,'sets':sets},indent=2,ensure_ascii=False),encoding='utf-8')
    tmp.replace(PREFERENCES)


def remember(plan,profile):
    if profile not in PROFILES: raise ValueError('Choose TV, anime or movies.')
    group=family(plan)
    if not group['key']: raise ValueError('This disc has no usable label family. Choose a provider for this disc only.')
    name=plan.get('metadata_provider') or 'tmdb'
    ident=str(plan.get('provider_id') if name!='tmdb' else plan.get('tmdb_id') or '')
    if name not in PROVIDERS or not re.fullmatch(r'[1-9][0-9]{0,9}',ident):
        raise ValueError('Apply and save a provider match before remembering it.')
    if plan.get('kind') not in ('tv','movie') or (profile=='movie')!=(plan['kind']=='movie'):
        raise ValueError('Choose a profile matching this saved TV or movie plan.')
    if name in ('anidb','tvdb'):
        import metadata_plan
        metadata_plan.validate_plan(copy.deepcopy(plan))
    row={**group,'provider':name,'id':ident,'title':plan.get('title') or '', 'kind':plan['kind'],
         'order':(plan.get('episode_order') or 'default') if name!='tmdb' else 'default','profile':profile,'updated':time.time()}
    with LOCK:
        sets=_read();sets[group['key']]=row;_write(sets)
    return row


def forget(key):
    with LOCK:
        sets=_read();sets.pop(str(key),None);_write(sets)


def view(plan=None):
    with LOCK: sets=_read()
    result={'preferences':sorted(sets.values(),key=lambda row:row['label'].casefold())}
    if plan is not None:
        group=family(plan)
        result.update(family=group,preference=sets.get(group['key']))
    return result


def annotate(plan,cfg):
    """Hints only: never rewrite a reviewed provider, season, item or destination."""
    if plan.get('kind') not in ('tv','movie') or plan.get('status')=='filed': return
    try:
        choice=view(plan)['preference']
        profile=choice['profile'] if choice else ('movie' if plan['kind']=='movie' else 'tv')
        order=priority(cfg,profile)
    except ValueError as exc:
        plan['provider_notice']=str(exc);plan['hold']=True;return
    plan.pop('provider_preference',None);plan.pop('provider_notice',None)
    if choice:
        plan['provider_preference']=choice
        name=plan.get('metadata_provider') or 'tmdb'
        ident=str(plan.get('provider_id') if name!='tmdb' else plan.get('tmdb_id') or '')
        if name!=choice['provider'] or ident!=choice['id'] or (plan.get('episode_order') or 'default')!=choice['order']:
            plan['hold']=True
            plan['provider_notice']='A provider choice is saved for this disc set. Load it and check the new disc’s episode assignments before filing.'
    elif (not order or order[0]!='tmdb') and not plan.get('edited'):
        plan['hold']=True
        plan['provider_notice']='Your preferred provider needs review. Search using your configured priority and check the match before filing.'
