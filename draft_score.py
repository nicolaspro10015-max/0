from typing import Dict, List, Tuple, Any
import math

GAMMA = 1.0  # Коэффициент для «реализации синергии»

def compute_player_pool_fit(match_players: List[Dict], player_hero_pool: Dict[int, Dict[int, Dict[str,Any]]]) -> float:
    """
    Подгон по пулу игрока: насколько опытен игрок с выбранным героем.
    Возвращает значение [0..1].
    """
    total = 0.0
    weight_sum = 0.0
    for p in match_players:
        acc = p.get("account_id") or 0
        hero = p.get("hero_id")
        role_weight = 1.0  # можно учитывать роль, если есть
        pool = player_hero_pool.get(acc, {})
        he = pool.get(hero) if pool else None
        if he:
            games = he.get("games",0.0)
            conf = min(1.0, math.log10(games+1)/4.0)
            wr = he.get("winrate", 0.5)
            impact = he.get("avg_impact", 1.0)
            score = conf * (0.4*wr + 0.6 * (impact/(impact+1)))
        else:
            score = 0.2  # неизвестный герой для игрока
        total += score * role_weight
        weight_sum += role_weight
    return total / max(1e-6, weight_sum)

def compute_team_synergy(hero_list: List[int], pairwise_synergy: Dict[Tuple[int,int], Dict[str,Any]], player_pool: Dict[int, Dict[int, Dict[str,Any]]]=None, players_for_heroes: Dict[int,int]=None) -> float:
    """
    Оценивает синергию внутри команды героев.
    Optionally, используем winrate игроков на этих героях для корректировки.
    Возвращает [0..1].
    """
    agg = 0.0
    count = 0
    for i in range(len(hero_list)):
        for j in range(i+1, len(hero_list)):
            a = min(hero_list[i], hero_list[j]); b = max(hero_list[i], hero_list[j])
            key = (a,b)
            rec = pairwise_synergy.get(key)
            if rec:
                pair_wr = rec.get("winrate", 0.5)
                f = 1.0
                if players_for_heroes and player_pool:
                    acc_a = players_for_heroes.get(hero_list[i])
                    acc_b = players_for_heroes.get(hero_list[j])
                    wa = player_pool.get(acc_a, {}).get(hero_list[i], {}).get("winrate", 0.5) if acc_a else 0.5
                    wb = player_pool.get(acc_b, {}).get(hero_list[j], {}).get("winrate", 0.5) if acc_b else 0.5
                    f = (wa * wb) ** GAMMA
                agg += pair_wr * f
            else:
                agg += 0.45  # нейтральное значение для неизвестной пары
            count += 1
    return (agg / count) if count>0 else 0.5

def compute_counter_score(team_a: List[int], team_b: List[int], counter_matrix: Dict[Tuple[int,int], Dict[str,Any]]) -> float:
    """
    Оценка того, насколько команда B контрит команду A (0..1).
    Предполагаем, что counter_matrix[(x,y)] содержит долю побед команды с героем y над x.
    """
    total = 0.0; cnt = 0
    for opp in team_a:
        for pick in team_b:
            key = (opp, pick)  # ориентированный ключ: герой команды A vs героя команды B
            rec = counter_matrix.get(key)
            if rec:
                total += rec.get("counter_strength", rec.get("winrate", 0.5))
            else:
                total += 0.5
            cnt += 1
    return total / max(1, cnt)

def compute_draft_total(radiant_heroes: List[int], dire_heroes: List[int], match_players: List[Dict],
                        player_hero_pool: Dict, pairwise_synergy: Dict, counter_matrix: Dict, hero_meta: Dict,
                        h2h_bonus: float = 0.0) -> Dict[str,float]:
    """
    Возвращает итоговые оценки драфта (0..1000) для Radiant и Dire и детали расчета.
    """
    radiant_players = [p for p in match_players if p.get("side")=="radiant"]
    dire_players = [p for p in match_players if p.get("side")=="dire"]

    pool_fit_r = compute_player_pool_fit(radiant_players, player_hero_pool)
    pool_fit_d = compute_player_pool_fit(dire_players, player_hero_pool)

    synergy_r = compute_team_synergy(radiant_heroes, pairwise_synergy,
                                     player_pool=player_hero_pool, players_for_heroes={p["hero_id"]: p.get("account_id") for p in radiant_players})
    synergy_d = compute_team_synergy(dire_heroes, pairwise_synergy,
                                     player_pool=player_hero_pool, players_for_heroes={p["hero_id"]: p.get("account_id") for p in dire_players})

    # meta-fit: средний winrate героев из глобальной меты
    def meta_fit(hero_list):
        vals = []
        for h in hero_list:
            rec = hero_meta.get(h)
            vals.append(rec.get("winrate", 0.5) if rec else 0.5)
        return sum(vals)/max(1,len(vals))
    meta_r = meta_fit(radiant_heroes)
    meta_d = meta_fit(dire_heroes)

    # как команда контрит оппонента
    counter_r = compute_counter_score(radiant_heroes, dire_heroes, counter_matrix)
    counter_d = compute_counter_score(dire_heroes, radiant_heroes, counter_matrix)

    # веса компонентов
    w_core = 2.5; w_meta = 1.8; w_counter = 2.2; w_pool = 2.0; w_h2h = 0.7; w_talent = 0.8
    # TalentFit (в данном примере приравнен к meta)
    talent_r = meta_r; talent_d = meta_d

    raw_r = w_core*synergy_r + w_meta*meta_r + w_counter*counter_r + w_pool*pool_fit_r + w_h2h*h2h_bonus + w_talent*talent_r
    raw_d = w_core*synergy_d + w_meta*meta_d + w_counter*counter_d + w_pool*pool_fit_d + w_h2h*(-h2h_bonus) + w_talent*talent_d

    raw_max = w_core + w_meta + w_counter + w_pool + w_h2h + w_talent
    score_r = int((raw_r / raw_max) * 1000)
    score_d = int((raw_d / raw_max) * 1000)

    return {
        "radiant_raw": raw_r, "dire_raw": raw_d,
        "radiant_score": max(0, min(1000, score_r)),
        "dire_score": max(0, min(1000, score_d)),
        "breakdown": {
            "synergy_r": synergy_r, "synergy_d": synergy_d,
            "pool_fit_r": pool_fit_r, "pool_fit_d": pool_fit_d,
            "meta_r": meta_r, "meta_d": meta_d,
            "counter_r": counter_r, "counter_d": counter_d
        }
    }
