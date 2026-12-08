"""Explicit provider episode mappings shared by AniDB and TheTVDB."""
import copy
import re


class Error(ValueError):
    pass


def episode_position(ep):
    if ep.get('provider') == 'tvdb':
        return ep['season'], ep['number']
    code = ep['code']
    if ep['type']=='1' and re.fullmatch(r'[1-9][0-9]*',code):
        return 1,int(code)
    if ep['type']=='2' and re.fullmatch(r'S[1-9][0-9]*',code):
        return 0,int(code[1:])
    return None  # Credits, trailers, parodies and other records remain extras.


def episode_names(plan, season, numbers):
    import identify
    prefix = identify.fs_safe(plan['title'] + (f" ({plan['year']})" if plan.get('year') else ''))
    entries = {episode_position(ep):ep for ep in plan.get(plan.get('metadata_provider') or 'anidb',{}).get('episodes',[]) if episode_position(ep) is not None}
    result = []
    for number in numbers:
        ep = entries.get((season,number))
        if not ep:
            raise Error(f'The selected provider/order has no season {season}, episode {number}. Select an episode from its list.')
        result.append(f'{prefix} - s{season:02d}e{number:02d}' + (f" - {identify.fs_safe(ep['title'])}" if ep['title'] else ''))
    return result


def preview(old, entry, assignments, cfg, kind='tv'):
    """No files are read, moved or saved. Every source receives an explicit mapping."""
    import identify
    if old.get('status')=='filed' or old.get('filing') or any(i.get('filed_to') for i in old.get('items',[])):
        raise Error('Provider selection is available before filing; existing filed media is left unchanged.')
    if kind not in ('tv','movie'):
        raise Error('Choose TV/anime or movie filing.')
    provider = entry.get('provider')
    if provider not in ('anidb','tvdb'):
        raise Error('Unsupported metadata provider.')
    if provider == 'tvdb' and kind != 'tv':
        raise Error('TheTVDB matching currently files TV series only.')
    label = 'AniDB' if provider == 'anidb' else 'TheTVDB'
    code_key, unassigned_key = provider + '_codes', provider + '_unassigned'
    plan = copy.deepcopy(old)
    # Discard only derived provider metadata; preserve per-file audio edits and split boundaries.
    for key in ('tmdb_candidates','community_answer','proposed','subcheck','discdb_matched','dvdcompare_url','editions','edition','imdb_id','bonus_disc','anidb','tvdb'):
        plan.pop(key,None)
    plan.update(metadata_provider=provider,provider_id=entry['id'],tmdb_id='',show_key=provider+':'+entry['id'],
        episode_order=entry.get('order') or 'anidb',kind=kind,title=entry['title'],year=entry['year'],
        season=entry.get('season',1),edited=True,hold=True,status='proposed',match_source=label+' (explicitly selected in Review)')
    plan[provider] = copy.deepcopy(entry)
    # Keep read/quality warnings when replacing the previous provider's guesses.
    obsolete = ('tmdb', 'tvmaze', 'omdb', 'anidb uses its own entry', 'thetvdb uses its own entry', 'season number not in the disc label',
                'no earlier disc of this season', 'already in library:',
                "extras will go into the movie's existing folder", 'this looks like a bonus disc')
    warning = label + ' uses its own entry and episode order. Check every mapping before filing.'
    plan['warnings'] = list(dict.fromkeys([w for w in old.get('warnings', [])
        if not any(term in w.lower() for term in obsolete)] + [warning]))
    root = identify.library_dirs(cfg)['tv' if kind=='tv' else 'movies']
    fmt = plan.get('format') or cfg['tv_format_folders' if kind=='tv' else 'movie_format_folders']['dvd']
    prefix = identify.fs_safe(entry['title'] + (f" ({entry['year']})" if entry['year'] else ''))
    folder = prefix + f" [{provider}id-{entry['id']}]"
    plan['library_dir'] = '\\'.join(p for p in (root,fmt if cfg.get('format_folders') else '',folder) if p)
    by_code = {e['code']:e for e in entry['episodes']}
    seen, main = set(),0
    if not isinstance(assignments,dict):
        raise Error('Assign the ripped files to provider episodes first.')
    for item in plan.get('items',[]):
        for other in ('anidb','tvdb'):
            if other != provider:
                item.pop(other+'_codes',None)
                item.pop(other+'_unassigned',None)
        source = item['source']
        choice = str(assignments.get(source,'')).strip().upper()
        if not choice:
            raise Error(f'Choose provider episode codes, extra or skip for {source}.')
        for key in ('library_copy','shared_confidence','attach','attach_to'):
            item.pop(key,None)
        if choice=='SKIP':
            item['action']='skip'
            item[unassigned_key]=True
            continue
        item.pop(unassigned_key,None)
        if choice=='EXTRA':
            if item.get('needs_split'):
                raise Error(f'{source}: resolve the split before keeping it as an extra.')
            item.update(role='extra',action='move',category=item.get('category') or 'Other')
            item['dest_dir']=plan['library_dir'] + (f'\\Season {plan["season"]}' if kind=='tv' else '')
            for key in ('episode','episodes','season','attach','attach_to','library_copy',code_key):
                item.pop(key,None)
            continue
        codes = [v.strip() for v in choice.split(',')]
        if len(set(codes)) != len(codes) or any(code in seen for code in codes):
            raise Error('An episode was assigned more than once. Skip duplicate rips explicitly.')
        if any(code not in by_code for code in codes):
            raise Error(f'{source}: choose episode codes listed by this provider entry.')
        seen.update(codes)
        eps = [by_code[code] for code in codes]
        positions = [episode_position(ep) for ep in eps]
        item.update(action='move',note=label+' '+', '.join(codes))
        item[code_key] = codes
        if any(p is None for p in positions):
            if len(eps)!=1 or item.get('needs_split'):
                raise Error('Credits/trailers/other AniDB records must be mapped individually as extras.')
            item.update(role='extra',category='Other',name=identify.fs_safe(codes[0]+' - '+eps[0]['title']),
                        dest_dir=plan['library_dir'] + (f'\\Season {plan["season"]}' if kind=='tv' else ''))
            for key in ('episode','episodes','season'):
                item.pop(key,None)
        elif kind=='movie':
            if len(eps)!=1 or item.get('needs_split') or positions[0][0]!=1:
                raise Error('Movie filing needs one regular AniDB episode for the feature; assign other files as extras or skip.')
            main+=1
            item.update(role='main',name=prefix,dest_dir=plan['library_dir'])
            for key in ('episode','episodes','season'):
                item.pop(key,None)
        else:
            seasons={p[0] for p in positions}
            nums=[p[1] for p in positions]
            if len(seasons)!=1:
                raise Error('Regular episodes and specials cannot share one output file.')
            season=positions[0][0]
            names=episode_names(plan,season,nums)
            if item.get('needs_split'):
                if len(item.get('split',{}).get('starts',[]))!=len(nums):
                    raise Error(f'{source}: provide one provider episode per existing split part.')
                item['split']['names']=names
            elif len(nums)>1 and nums!=list(range(nums[0],nums[-1]+1)):
                raise Error('Combined episode files need consecutive episode numbers in order.')
            item.update(role='episode',season=season,episode=nums[0],episodes=nums,name=names[0],
                        dest_dir=plan['library_dir']+('\\Specials' if season==0 else f'\\Season {season}'))
            if len(nums)>1 and not item.get('needs_split'):
                item['name']=f'{prefix} - s{season:02d}e{nums[0]:02d}-e{nums[-1]:02d}'
    if kind=='movie' and main!=1:
        raise Error('Choose exactly one movie feature; use TV/anime layout for multiple episodes.')
    validate_plan(plan)
    return plan


def validate_plan(plan):
    provider = plan.get('metadata_provider')
    if provider not in ('anidb','tvdb'):
        return
    if provider == 'tvdb' and (plan.get('kind') != 'tv' or plan.get('episode_order') != plan.get('tvdb',{}).get('order')):
        raise Error('TheTVDB entry/order is inconsistent. Select it again.')
    if provider == 'tvdb' and plan.get('season') != plan.get('tvdb',{}).get('season'):
        raise Error('Choose the season in TheTVDB matching before changing its assignments.')
    if plan.get('tmdb_id') or str(plan.get('provider_id'))!=str(plan.get(plan.get('metadata_provider') or 'anidb',{}).get('id')):
        raise Error('Provider identity is inconsistent. Select the entry again.')
    if provider=='anidb' and plan.get('kind')=='tv' and plan.get('season') != 1:
        raise Error('An AniDB entry uses Season 1 for regular episodes and Season 0 for specials, without a TMDB season mapping.')
    seen=set()
    for item in plan.get('items',[]):
        if item.get('action')=='move' and item.get(provider+'_unassigned'):
            raise Error('Map the skipped file to a provider episode or extra before keeping it.')
        if item.get('action')!='move' or item.get('role')!='episode':
            continue
        season=item.get('season')
        numbers=item.get('episodes') or [item.get('episode')]
        episode_names(plan,season,numbers)
        for number in numbers:
            if (season,number) in seen:
                raise Error('An episode is assigned more than once.')
            seen.add((season,number))
        if item.get('episode') != numbers[0]:
            raise Error('Provider episode fields disagree. Select the episode again.')
        item[provider+'_codes']=[(f'S{season:02d}E{number:02d}' if provider=='tvdb' else ('S' if season==0 else '')+str(number)) for number in numbers]
