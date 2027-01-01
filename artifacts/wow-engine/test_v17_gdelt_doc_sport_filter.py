"""Focused tests for sport relevance filtering on the GDELT DOC path."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from v17 import public_gdelt_discovery as runner

NOW = datetime(2026, 11, 24, 16, 15, tzinfo=timezone.utc)

# Stored DOC article records from the Dec 2026 audit that belong to another
# sport, another league, or no sport.
STORED_WRONG_DOC_ARTICLES = (
    ("basketball_ncaab", "https://www.sltrib.com/news/2026/12/31/notable-utahns-who-died-2026/", "The notable Utahns who died in 2026 : Politicians , athletes , artists and more"),
    ("basketball_ncaab", "https://www.womenshealthmag.com/life/a74819544/sienna-betts-ucla-mental-health/", "Sienna Betts Is Making a Name for Herself at UCLA"),
    ("basketball_ncaab", "https://www.ack.net/news/2026-the-year-at-a-glance/article_952d44a5-b68b-41b2-9a3e-e6fa912b596e.html", "2026 : The year at a glance"),
    ("basketball_ncaab", "https://www.diariodaregiao.com.br/m/um-ano-de-promessas-turbulencias-e-recomecos.1796265041621", "Retrospectiva 2026 em Rio Preto : promessas , turbulências e recomeços"),
    ("basketball_ncaab", "https://sapo.pt/artigo/do-algarve-ao-mundo-os-acontecimentos-que-marcaram-2026-6b363f2d4ecad1b7e512adb4", "Do Algarve ao mundo , os acontecimentos que marcaram 2026"),
    ("basketball_ncaab", "https://www.aol.com/articles/unc-nearly-broke-gio-lopez-093121000.html", "UNC nearly broke Gio Lopez spirit . Wake Forest helped him rediscover something bigger"),
    ("basketball_ncaab", "https://www.ilyo.co.kr/?ac=article_view&entry_id=514366", "1위와 꼴찌 단 3경기 차 … 여자프로농구 역대급 순위 싸움"),
    ("basketball_ncaab", "https://fox56.com/station/contests/mytv-wqmy-odonnell-law-scholar-athlete", "MyTV WQMY ODonnell Law Scholar Athlete"),
    ("basketball_ncaab", "https://www.el-carabobeno.com/especialista-venezolano-realiza-evaluaciones-biomecanicas-a-nadadores-de-cuatro-estados/", "Especialista venezolano realiza evaluaciones biomecánicas a nadadores de cuatro estados"),
    ("basketball_ncaab", "https://www.mavsmoneyball.com/mavericks-features-profiles/65086/santi-aldama-has-found-his-place-in-dallas-we-want-to-be-the-best-second-unit-in-the-league", "Santi Aldama has found his place in Dallas .  We want to be the best second unit"),
    ("basketball_nba", "https://nypost.com/2026/12/30/betting/aaron-rodgers-next-team-odds-chances-that-future-hall-of-famer-joins-giants-revealed/", "Aaron Rodger next team odds : Chances that future Hall - of - Famer joins Giants revealed"),
    ("americanfootball_ncaaf", "https://www.centrometeoitaliano.it/salute/le-tre-abitudini-del-sonno-che-potrebbero-invecchiare-il-cervello-in-silenzio-185742/", "Le tre abitudini del sonno che potrebbero invecchiare il cervello in silenzio"),
    ("soccer", "https://www.trentonian.com/2026/12/03/guest-oped-trenton-250-and-the-work-ahead-reed-gusciora-oped/", "Guest Oped : Trenton 250 and the Work Ahead [ REED GUSCIORA OPED ]"),
    ("soccer", "https://www.globalmedia.mx/articles/caso_dulce_estudiante_enfrentara_proceso_en_libertad_por_homicidio_culposo_de_companera", "Caso Dulce : estudiante enfrentará proceso en libertad por homicidio culposo de compañera"),
    ("soccer", "https://mymotherlode.com/news/world/11346726/alcaraz-and-spain-through-to-davis-cup-final-after-2-0-win-against-britain.html", "Alcaraz and Spain through to Davis Cup final after 2 - 0 win against Britain"),
    ("soccer", "https://www.elconfidencial.com/cultura/2026-11-28/las-historias-mas-sorprendentes-del-ajedrez_4465941/", "De un cadáver en un río a las partidas con Bogart : las historias más sorprendentes del ajedrez"),
    ("soccer", "https://www.courant.com/2026/11/27/postponed-macys-100th-thanksgiving-parade-mostly-the-same-but-now-with-ll-cool-j-and-gloria-gaynor/", "Postponed Macy 100th Thanksgiving parade mostly the same , but now with LL Cool J and Gloria Gaynor – Hartford Courant"),
    ("soccer", "https://www.correiodopovo.com.br/blogs/h%c3%a1-um-s%c3%a9culo-no-cp/o-crime-brutal-que-chocou-porto-alegre-1.1767296", "O crime brutal que chocou Porto Alegre"),
    ("soccer", "https://www.ultimahora.es/deportes/palma-futsal/2026/11/25/2757017/dennis-cavalcanti-portero-goleador-del-palma-futsal.html", "Dennis Cavalcanti , el portero - goleador del Palma Futsal"),
    ("soccer", "https://www.ilgazzettino.it/nordest/omicidio_favaretto_castelmenardo_rapina_preganziol-9910569.html", "Omicidio di via Castelmenardo , due dei giovani della baby gang a processo accusati anche di aver pestato e rapinato un 16enne dieci giorni prima"),
    ("soccer", "https://www.mundodeportivo.com/baloncesto/nba/20261125/1004255205/dos-dias-vestuario-campeones-knicks-bailes-bromas-personaje.html", "Dos días dentro del vestuario de los campeones Knicks : bailes , bromas y mucho  personaje"),
    ("soccer", "https://blog.wenxuecity.com/myblog/80947/202611/19586.html", "青烟一缕入大漠 ( 一百一十二 ) 女乒教练 - 招兵买马 - 博客"),
    ("soccer", "https://wbt.com/1652635/the-tj-ritchie-show-the-real-story-behind-thanksgiving/", "The TJ Ritchie Show : The Real Story Behind Thanksgiving"),
    ("baseball_mlb", "https://nypost.com/2026/11/20/betting/puca-nacua-fantasy-outlook-davante-adams-is-the-ultimate-fantasy-league-winner-after-stunning-surgery-news/", "Puka Nacua fantasy outlook : Davante Adams is the ultimate fantasy league winner after stunning surgery news"),
)

# Stored DOC article records from the same audit that are on-target, including
# rows with no English sport marker or no marker in the title.
STORED_TRUE_DOC_ARTICLES = (
    ("soccer", "https://www.clickorlando.com/news/2026/12/19/laborda-scores-and-the-whitecaps-defeat-the-revolution-1-0-for-the-mls-cup/", "Laborda scores and the Whitecaps defeat the Revolution 1-0 for the MLS Cup"),
    ("soccer", "https://www.ghanamma.com/2026/12/24/kerr-to-rejoin-chelsea-six-months-after-leaving-51/", "Kerr To Rejoin Chelsea Six Months After Leaving – Ghanamma . com"),
    ("soccer", "https://www.vetogate.com/5797697", "التماس بشأن شيكو بانزا ، تحرك عاجل من الزمالك ضد لجنة الحكام بعد مواجهة الطلائع"),
    ("soccer", "https://baomoi.com/dinh-bac-voi-dau-an-trong-chien-thang-cua-clb-bong-da-cong-an-ha-noi-c56747768.epi", "Đình Bắc với dấu ấn trong chiến thắng của CLB Bóng đá Công an Hà Nội"),
    ("soccer", "https://www.aol.co.uk/articles/uswnt-seemingly-easy-path-qualify-023433000.html", "The USWNT seemingly has an easy path to qualify for the World Cup , but coach Emma Hayes doesnt want to hear it"),
    ("basketball_nba", "https://www.z93jamz.com/2026/12/30/payton-pritchard-red-hot-celtics-set-sights-on-bulls/", "Payton Pritchard , red - hot Celtics set sights on Bulls"),
    ("basketball_nba", "https://www.si.com/betting/celtics-vs-bulls-prediction-odds-and-best-nba-prop-bets-for-wednesday-dec-30-2026", "Celtics vs . Bulls Prediction , Odds and Best NBA Prop Bets for Wednesday , Dec . 30"),
    ("basketball_ncaab", "https://www.ncaa.com/news/basketball-men/article/2026-11-24/bracket-preview", "Selection committee releases the latest bracket preview"),
    ("icehockey_nhl", "https://blackhawkup.com/patrick-kane-headed-to-injured-reserve-with-tweaks-to-the-lineup-announced-01m8fec4enhm", "Patrick Kane headed to injured reserve , with tweaks to the lineup announced"),
    ("icehockey_nhl", "https://www.orovillemr.com/2026/12/04/san-jose-sharks-mason-marchment-new-york-islanders/", "San Jose Sharks use big second period to beat New York Islanders"),
    ("americanfootball_nfl", "https://www.azfamily.com/2026/11/20/arizona-cardinals-injury-crisis-meets-chiefs-high-powered-offense/", "Arizona Cardinal injury crisis meets Chief high - powered offense"),
    ("baseball_mlb", "https://twinsdaily.com/minnesota-twins-news/twins/twins-expected-to-non-tender-trevor-larnach-r21492/", "Twins Expected to Non - Tender Trevor Larnach"),
    ("cricket", "https://www.geosuper.tv/latest/62326-aiden-markram-apologises-after-bat-hits-spectator-following-test-dismissal", "Aiden Markram apologises after bat hits spectator following Test dismissal"),
    ("mma", "https://www.mmamania.com/ufc-news/488168/ilia-topuria-blames-shoulder-injury-for-brother-aleksandres-ufc-qatar-loss-tells-critics-where-to-shove-it", "Ilia Topuria blames shoulder injury for brother UFC Qatar loss"),
)


@pytest.mark.parametrize("sport_key,url,title", STORED_WRONG_DOC_ARTICLES)
def test_doc_filter_rejects_stored_wrong_sport_and_non_sport_articles(
        sport_key, url, title):
    assert runner._doc_article_matches_sport(sport_key, url, title) is False


@pytest.mark.parametrize("sport_key,url,title", STORED_TRUE_DOC_ARTICLES)
def test_doc_filter_keeps_stored_on_target_articles(sport_key, url, title):
    assert runner._doc_article_matches_sport(sport_key, url, title) is True


# Plausible sports headlines without an explicit league marker must not be
# dropped by ambiguous words, blog/life paths, query strings or nav lists.
VALID_DOC_ARTICLES = (
    ("americanfootball_nfl",
     "https://www.azfamily.com/2026/11/20/cardinals-quarterback-concussion-protocol/",
     "Cardinals quarterback clears concussion protocol"),
    ("soccer",
     "https://www.example.com/blogs/match-report/",
     "Late goal seals derby win in stoppage time"),
    ("soccer",
     "https://www.example.com/life/player-profile/",
     "Midfielder opens up about long recovery"),
    ("soccer",
     "https://www.example.com/story/derby?ref=/betting/",
     "Late goal seals derby win"),
    ("soccer",
     "https://www.example.com/article/1",
     "Late goal seals derby win - Sports , NBA , Opinion , Weather"),
    ("tennis",
     "https://www.example.com/story/wimbledon-preview/",
     "Wimbledon final preview : key matchups"),
    ("tennis",
     "https://www.example.com/story/davis-cup-final/",
     "Alcaraz and Spain through to Davis Cup final"),
)


@pytest.mark.parametrize("sport_key,url,title", VALID_DOC_ARTICLES)
def test_doc_filter_keeps_valid_sport_headlines(sport_key, url, title):
    assert runner._doc_article_matches_sport(sport_key, url, title) is True


def _doc_result(articles):
    return SimpleNamespace(
        ok=True, code="SOURCE_FETCH_OK", status=200,
        observed_at=NOW.isoformat(), retry_after_seconds=None,
        data={"articles": articles},
    )


def test_discover_filters_wrong_doc_articles_and_keeps_true_articles(monkeypatch):
    true_article = {
        "source_url": STORED_TRUE_DOC_ARTICLES[0][1],
        "title": STORED_TRUE_DOC_ARTICLES[0][2],
    }
    wrong_article = {
        "source_url": STORED_WRONG_DOC_ARTICLES[19][1],
        "title": STORED_WRONG_DOC_ARTICLES[19][2],
    }
    monkeypatch.setattr(
        runner, "fetch_gdelt_news",
        lambda *a, **k: _doc_result([true_article, wrong_article]))
    monkeypatch.setattr(
        runner, "fetch_gdelt_gkg_news",
        lambda *a, **k: pytest.fail("GKG fallback must not run after DOC 200"))
    receipt = runner.discover(NOW, sport="soccer")
    assert receipt["source_status"] == "OK"
    assert receipt["source_code"] == "SOURCE_FETCH_OK"
    assert receipt["acquisition_path"] == "GDELT_DOC"
    assert receipt["articles"] == [true_article]
    assert receipt["article_count"] == 1
    assert receipt["can_execute"] is False


def test_discover_blocks_when_doc_filter_removes_all_articles(monkeypatch):
    wrong_article = {
        "source_url": STORED_WRONG_DOC_ARTICLES[12][1],
        "title": STORED_WRONG_DOC_ARTICLES[12][2],
    }
    monkeypatch.setattr(
        runner, "fetch_gdelt_news",
        lambda *a, **k: _doc_result([wrong_article]))
    monkeypatch.setattr(
        runner, "fetch_gdelt_gkg_news",
        lambda *a, **k: pytest.fail("GKG fallback must not run after DOC 200"))
    receipt = runner.discover(NOW, sport="soccer")
    assert receipt["source_status"] == "BLOCKED"
    assert receipt["source_code"] == "SOURCE_NO_VALID_NEWS"
    assert receipt["articles"] == []
    assert receipt["article_count"] == 0
    assert receipt["attempt_count"] == 1
    assert receipt["acquisition_path"] == "GDELT_DOC"
    assert receipt["fallback_status"] == "NOT_ATTEMPTED"
    assert receipt["retry_deferred"] is False
    assert receipt["can_execute"] is False
