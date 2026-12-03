from scripts.build_incremental_candidates import is_mainland_china_node_name


def test_mainland_china_names_are_excluded():
    for name in ("中国节点 01", "China Mainland 02", "🇨🇳 CN-3", "CN_7", "Shenzhen 01", "上海联通"):
        assert is_mainland_china_node_name(name), name


def test_taiwan_names_are_preserved_even_with_china_flag():
    for name in ("🇹🇼 台湾节点", "🇹🇼 🇨🇳 台湾 | TWN", "Taiwan TW-01", "TWN-02"):
        assert not is_mainland_china_node_name(name), name


def test_other_regions_are_not_excluded():
    for name in ("🇺🇸 US-01", "Japan Tokyo", "Singapore SG", "Hong Kong HK"):
        assert not is_mainland_china_node_name(name), name
