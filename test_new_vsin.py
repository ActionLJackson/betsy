from bs4 import BeautifulSoup

html_doc = """
<div class="table-responsive">
<table class="table table-sm mb-0">
<thead>
<tr class="div_dark1">
<th class="text-center" style="min-width:5.9rem;">
<span class="badge bg-primary font-12">53 Picks</span>
</th>
<th class="" style="min-width:42.6rem;"><div class="sdsbtn-group"><a href="/propicks/eventdate/?eventdate=2025-08-19" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold" role="button"><i class="fa fa-sort" aria-hidden="true"></i> Recent</a></div>&nbsp;<div class="sdsbtn-group"><a href="/propicks/eventdate/?eventdate=2025-08-19&amp;filter=sport" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold" role="button"><i class="fa fa-sort" aria-hidden="true"></i> Sport</a></div>&nbsp;<div class="sdsbtn-group"><a href="/propicks/eventdate/?eventdate=2025-08-19&amp;filter=expert" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold" role="button"><i class="fa fa-sort" aria-hidden="true"></i> Expert</a></div></th>
<th class="text-center" style="min-width:4.5rem;"></th>
<th class="text-center" style="min-width:4.5rem;"></th>
</tr>
</thead>
<tbody>
<tr>
</tr><tr class="div_dark"><td colspan="5"><span class="fw-bold font-14 p-2">Tuesday August 19th, 2025</span></td></tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=wnba&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">WNBA   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1003" class="fw-bold txt-color-vsinred">Wes Reynolds</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN Tonight</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 11:52 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
146</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819WNBA06108">
<span style""="" class="fw-bold">Dream at Aces [LIVE] - UNDER (166.5) (-115)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1003" class="fw-bold txt-color-vsinred">Wes Reynolds</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN Tonight</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 09:33 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
BET365</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
18</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00010">
<span style""="" class="fw-bold">Kyle Hendricks (Angels) UNDER 15.5 Outs Recorded (-180)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1003" class="fw-bold txt-color-vsinred">Wes Reynolds</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN Tonight</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 07:29 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
CIRCA</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
7</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00008">
<span style""="" class="fw-bold">Rangers at Royals - OVER (8) (-125)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=wnba&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">WNBA   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1003" class="fw-bold txt-color-vsinred">Wes Reynolds</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN Tonight</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 07:18 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
7</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819WNBA06101">
<span style""="" class="fw-bold">Angel Reese (Sky) UNDER 9.5 Rebounds (-130)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1003" class="fw-bold txt-color-vsinred">Wes Reynolds</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN Tonight</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 06:47 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
BET365</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
4</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00028">
<span style""="" class="fw-bold">Kai-wei Teng (Giants) UNDER 3.5 Strikeouts (-165)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=wnba&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">WNBA   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1003" class="fw-bold txt-color-vsinred">Wes Reynolds</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN Tonight</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 06:44 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
BETMGM</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
19</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819WNBA06101">
<span style""="" class="fw-bold">Ariel Atkins (Sky) OVER 10.5 Points (-120)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1003" class="fw-bold txt-color-vsinred">Wes Reynolds</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN Tonight</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 06:41 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
BETMGM</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
7</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00002">
<span style""="" class="fw-bold">Orioles at Red Sox - OVER (9) (-120)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1003" class="fw-bold txt-color-vsinred">Wes Reynolds</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN Tonight</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 06:31 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
BET365</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
18</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00028">
<span style""="" class="fw-bold">Nick Pivetta (Padres) UNDER 18.5 Outs Recorded (-200)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1003" class="fw-bold txt-color-vsinred">Wes Reynolds</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN Tonight</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 06:25 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
FD</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
19</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00017">
<span style""="" class="fw-bold">Cristopher Sanchez (Phillies) OVER 17.5 Outs Recorded (-194)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1023" class="fw-bold txt-color-vsinred">Pauly Howard</a>
&nbsp;-&nbsp;<span class="fw-bold">Follow the Money</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 05:04 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
-</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12" style"word-wrap:="" break-word;"="">
<span style""="" class="fw-bold">All Teams to Score: Yes (+650)</span></div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 04:54 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
6 - 4</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00010">
<span style""="" class="fw-bold">Money Line - Reds (-136) at Angels [Greene vs Hendricks]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1016" class="fw-bold txt-color-vsinred">Jonathan Von Tobel</a>
&nbsp;-&nbsp;<span class="fw-bold">Money Moves</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 04:20 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
CIRCA</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
0 - 1</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00030">
<span style""="" class="fw-bold">Money Line - Astros (+133) at Tigers [Brown vs Skubal]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1003" class="fw-bold txt-color-vsinred">Wes Reynolds</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN Tonight</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 04:15 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
BET365</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
18</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00023">
<span style""="" class="fw-bold">Max Scherzer (Blue Jays) OVER 17.5 Outs Recorded (-140)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1019" class="fw-bold txt-color-vsinred">Stormy Buonantony</a>
&nbsp;-&nbsp;<span class="fw-bold">Money Moves</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 04:08 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
CIRCA</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
7 - 3</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00023">
<span style""="" class="fw-bold">Money Line - Blue Jays (-143) at Pirates [Scherzer vs Keller]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=wnba&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">WNBA   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1003" class="fw-bold txt-color-vsinred">Wes Reynolds</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN Tonight</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 04:03 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
BETMGM</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
4</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819WNBA06106">
<span style""="" class="fw-bold">Sabrina Ionescu (Liberty) OVER 4.5 Rebounds (-115)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1700" class="fw-bold txt-color-vsinred">Adam Schein</a>
&nbsp;-&nbsp;<span class="fw-bold">Make It Rain</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 03:59 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
6</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00030">
<span style""="" class="fw-bold">Hunter Brown (Astros) OVER 6.5 Strikeouts (+110)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1700" class="fw-bold txt-color-vsinred">Adam Schein</a>
&nbsp;-&nbsp;<span class="fw-bold">Make It Rain</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 03:58 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
10</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00030">
<span style""="" class="fw-bold">Tarik Skubal (Tigers) OVER 7.5 Strikeouts (+115)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1456" class="fw-bold txt-color-vsinred">Jeff Erickson</a>
&nbsp;-&nbsp;<span class="fw-bold">Prop Points</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 02:47 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
6</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00030">
<span style""="" class="fw-bold">Hunter Brown (Astros) UNDER 6.5 Strikeouts (-140)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1150" class="fw-bold txt-color-vsinred">Nick Whalen</a>
&nbsp;-&nbsp;<span class="fw-bold">Prop Points</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 02:46 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
5 - 6</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00025">
<span style""="" class="fw-bold">Money Line - Guardians (+104) at Diamondbacks</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 02:43 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
3 - 6</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00009">
<span style""="" class="fw-bold">Run Line - Twins (-1) (+102) vs Athletics</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 02:30 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
4 - 7</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00015">
<span style""="" class="fw-bold">Run Line - Marlins (-1) (-102) vs Cardinals</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 01:11 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
3 - 4</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00002">
<span style""="" class="fw-bold">Run Line - Red Sox (-1) (+101) vs Orioles</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 01:11 PM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
7</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00002">
<span style""="" class="fw-bold">Orioles at Red Sox - OVER (9) (-128)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 09:49 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
6 - 4</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00019">
<span style""="" class="fw-bold">Run Line - Cubs (-1) (-102) vs Brewers [ GM 1 ]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 08:58 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
FD</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
12</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00017">
<span style""="" class="fw-bold">Cristopher Sanchez (Phillies) OVER 6.5 Strikeouts (+105)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 07:58 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
3</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00015">
<span style""="" class="fw-bold">Jakob Marsee (Marlins) OVER 1.5 Total Bases (+105) [ 0.5 units ]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 07:42 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
-</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12" style"word-wrap:="" break-word;"="">
<span style""="" class="fw-bold">Jakob Marsee | Ezequiel Tovar to each record a Hit = -118 (0.5 units)</span></div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 07:39 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
4</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00026">
<span style""="" class="fw-bold">Ezequiel Tovar (Rockies) OVER 1.5 Total Bases (+105) [ 0.5 units ]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 06:08 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
-</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00010">
<span style""="" class="fw-bold">Miguel Andujar | KeBryan Hayes to each record a Hit = -120 [ 0.5 units ]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 06:03 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
-</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight1 ">&nbsp;
PUSH</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00023">
<span style""="" class="fw-bold">Tommy Pham | Andrew McCutchen to each Strikeout = -160 [ 0.5 units ]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 05:58 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
2</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00004">
<span style""="" class="fw-bold">Shane Baz (Rays) OVER 1.5 Walks (-180) [ 0.5 units ]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 05:58 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
-</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00004">
<span style""="" class="fw-bold">Ben Rice | Aaron Judge to each record a Hit = +112 [ 0.5 units ]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 04:58 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
3</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00017">
<span style""="" class="fw-bold">Kyle Schwarber (Phillies) OVER 1.5 Hits + Runs + RBIs (-135) [ 0.5 units ]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1260" class="fw-bold txt-color-vsinred">Jensen Lewis</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN By the Books</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 04:57 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
-</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00030">
<span style""="" class="fw-bold">Hunter Brown 5+ K | Tarik Skubal 6+ K = -163 [ 0.5 units ]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1154" class="fw-bold txt-color-vsinred">Dustin Swedelson</a>
&nbsp;-&nbsp;<span class="fw-bold">Cashing Out</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 01:54 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
1 - 4</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB000192">
<span style""="" class="fw-bold">Money Line - Brewers (-115) at Cubs [ GM 2 ] [Woodruff vs Taillon]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1154" class="fw-bold txt-color-vsinred">Dustin Swedelson</a>
&nbsp;-&nbsp;<span class="fw-bold">Cashing Out</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 01:53 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
2 - 5</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00008">
<span style""="" class="fw-bold">Money Line - Rangers (-108) at Royals</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1154" class="fw-bold txt-color-vsinred">Dustin Swedelson</a>
&nbsp;-&nbsp;<span class="fw-bold">Cashing Out</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 01:52 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_blue p-0">
Player</div>
</td>
<td class="text-center no-bottom-border">
<div class="font-11 fw-bold scorebox_highlight game_highlight_gold p-0">
DK</div>
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
18</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00009">
<span style""="" class="fw-bold">Jacob Lopez (Athletics) OVER 15.5 Outs Recorded (-125)</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1154" class="fw-bold txt-color-vsinred">Dustin Swedelson</a>
&nbsp;-&nbsp;<span class="fw-bold">Cashing Out</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 01:50 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
13 - 3</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00004">
<span style""="" class="fw-bold">Money Line - Yankees (-144) at Rays</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1154" class="fw-bold txt-color-vsinred">Dustin Swedelson</a>
&nbsp;-&nbsp;<span class="fw-bold">Cashing Out</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 01:50 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
8</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00018">
<span style""="" class="fw-bold">Team Total - Mets OVER (5.5) (+108) at Nationals</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1154" class="fw-bold txt-color-vsinred">Dustin Swedelson</a>
&nbsp;-&nbsp;<span class="fw-bold">Cashing Out</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 01:48 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
7 - 3</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00023">
<span style""="" class="fw-bold">Money Line - Blue Jays (-150) at Pirates</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=mlb&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">MLB   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1154" class="fw-bold txt-color-vsinred">Dustin Swedelson</a>
&nbsp;-&nbsp;<span class="fw-bold">Cashing Out</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 01:47 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
0 - 1</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=20250819MLB00030">
<span style""="" class="fw-bold">Money Line - Astros (+143) at Tigers</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=tennis&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">TENNIS   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1070" class="fw-bold txt-color-vsinred">Gill Alexander</a>
&nbsp;-&nbsp;<span class="fw-bold">A Numbers Game</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 12:55 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
2 - 0</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=00328TEN00008152">
<span style""="" class="fw-bold">WTA Monterrey - Money Line - Antonia Ruzic ( +127 ) vs Anastasia Pavlyuchenkova</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=tennis&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">TENNIS   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1070" class="fw-bold txt-color-vsinred">Gill Alexander</a>
&nbsp;-&nbsp;<span class="fw-bold">A Numbers Game</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 12:54 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
0 - 2</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=00328TEN00008151">
<span style""="" class="fw-bold">WTA Monterrey - Money Line - Leolia Jeanjean ( +138 ) vs Elisabetta Cocciaretto</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=tennis&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">TENNIS   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1213" class="fw-bold txt-color-vsinred">Zachary Cohen</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN.com</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 12:31 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
0 - 2</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=00332TEN00008176">
<span style""="" class="fw-bold">Challenger Hersonissos4 - Money Line - Harry Wendelken ( +100 ) vs Jakub Paul</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=tennis&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">TENNIS   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1213" class="fw-bold txt-color-vsinred">Zachary Cohen</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN.com</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 12:31 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
1 - 2</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=00327TEN00007739">
<span style""="" class="fw-bold">Challenger Augsburg - Money Line - Maximilian Marterer ( -175 ) vs Christoph Negritu</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=tennis&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">TENNIS   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1213" class="fw-bold txt-color-vsinred">Zachary Cohen</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN.com</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 12:31 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
2 - 1</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=00327TEN00008241">
<span style""="" class="fw-bold">Challenger Augsburg - Money Line - Buvaysar Gadamauri ( +125 ) vs Jacopo Berrettini</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=tennis&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">TENNIS   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1213" class="fw-bold txt-color-vsinred">Zachary Cohen</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN.com</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 12:31 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
2 - 0</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=00327TEN00008238">
<span style""="" class="fw-bold">Challenger Augsburg - Money Line - Tadeas Paroulek ( -138 ) vs Corentin Denolly [ 1.5 units ]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=tennis&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">TENNIS   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1213" class="fw-bold txt-color-vsinred">Zachary Cohen</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN.com</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 12:30 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
2 - 1</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=00327TEN00007745">
<span style""="" class="fw-bold">Challenger Augsburg - Money Line - Gilles Arnaud Bailly ( +110 ) vs Juan Carlos Prado Angelo</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=tennis&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">TENNIS   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1213" class="fw-bold txt-color-vsinred">Zachary Cohen</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN.com</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 12:30 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
2 - 0</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=00327TEN00008237">
<span style""="" class="fw-bold">Challenger Augsburg - Money Line - Benito Sanchez Martinez ( +112 ) vs Daniel Masur [ 1.5 units ]</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=tennis&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">TENNIS   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1213" class="fw-bold txt-color-vsinred">Zachary Cohen</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN.com</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 12:30 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
2 - 0</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=00323TEN00008171">
<span style""="" class="fw-bold">Challenger Sofia2 - Money Line - Franco Agamenone ( +125 ) vs Lautaro Midon</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=tennis&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">TENNIS   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1213" class="fw-bold txt-color-vsinred">Zachary Cohen</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN.com</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 12:29 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
CAN</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight1 ">&nbsp;
CAN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=00323TEN00007682">
<span style""="" class="fw-bold">Challenger Sofia2 - Money Line - Sumit Nagal ( -115 ) vs Federico Coria</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=tennis&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">TENNIS   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1213" class="fw-bold txt-color-vsinred">Zachary Cohen</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN.com</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 12:27 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
2 - 1</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight4 ">&nbsp;
WIN</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=00317TEN00008139">
<span style""="" class="fw-bold">ATP WinstonSalem - Money Line - Luciano Darderi ( -115 ) vs Mackenzie McDonald</span></a>
</div></div>
</div>
</div>
</td>
</tr>
<tr><td class="text-center no-bottom-border bg-color-grey pt-1 pb-0">
<div class="sdsbtn-group"><a href="/propicks/sport/?sportid=tennis&amp;timeframe=current" class="sdsbtn sdsbtn-default sdsbtn-sm fw-bold text-decoration-underline" role="button">TENNIS   </a>
</div></td>
<td class="font-13 no-bottom-border div_sep">
<a href="/propicks/vsinexpert/?timeframe=current&amp;filter=&amp;vsinexpertid=1213" class="fw-bold txt-color-vsinred">Zachary Cohen</a>
&nbsp;-&nbsp;<span class="fw-bold">VSiN.com</span>&nbsp;-&nbsp;<span class="fw-bold font-11 txt-color-blue">2025-08-19 @ 12:27 AM EDT</span>
</td>
<td class="text-center no-bottom-border">
</td>
<td class="text-center no-bottom-border">
</td>
</tr>
<tr class="double-border">
<td colspan="1" class="text-center bg-color-grey">
<div class="padding-extra-1 scorebox_highlight game_highlight_light fw-bold">
0 - 2</div>
<hr>
<div class="padding-extra-1 scorebox_highlight box_highlight_for cell-highlight3 ">&nbsp;
LOSS</div>
</td>
<td colspan="3" style="white-space: normal;" class="div_sep">
<div class="card m-0">
<div class="card-body ps-2 pb-2 pt-2 pe-2 bg-color-grey">
<i class="fa fa-calendar" aria-hidden="true"></i>&nbsp;<a class="txt-color-blue" href="/propicks/eventdate/?eventdate=2025-08-19"><span class="fw-bold">Tuesday August 19th, 2025</span></a>
<hr>
<div class="row">
<div class="col-4 col-xl-12 pe-3" style"word-wrap:="" break-word;"="">
<i class="fa-solid fa-link txt-color-vsinred" aria-hidden="true"></i>&nbsp;&nbsp;
<a class="" href="/propicks/game/?gameid=00335TEN00008024">
<span style""="" class="fw-bold">US Open Qualifiers  - Money Line - Vitalia Diatchenko ( +140 ) vs Lucrezia Stefanini</span></a>
</div></div>
</div>
</div>
</td>
</tr>
</tbody>
</table>
</div>
"""

from bs4 import BeautifulSoup
import hashlib


soup = BeautifulSoup(html_doc, 'html.parser')

for row in soup.find_all('tr', class_='double-border'):
    # Find the row with the handicapper's name and details
    name_row = row.find_previous_sibling('tr')
    
    # Extract the name
    name_element = name_row.find('a', class_='fw-bold txt-color-vsinred')
    
    # Find the element containing the pick text
    pick_span = row.find_all('span', class_='fw-bold')
    pick_span = pick_span[1]

    if name_element and pick_span:
        name = name_element.text.strip()
        pick = pick_span.text.strip()
        
        unique_id = None
        
        # Strategy 1: Look for a gameid
        pick_link = pick_span.find_parent('a')
        if pick_link and pick_link.has_attr('href') and 'gameid=' in pick_link['href']:
            # Extract the gameid from the href URL
            unique_id = pick_link['href'].split('gameid=')[-1]
        
        # Strategy 2: If no gameid, create a composite key
        else:
            # Get expert ID and timestamp from the name row
            expert_link = name_row.find('a', class_='txt-color-vsinred')
            timestamp_span = name_row.find('span', class_='txt-color-blue')
            
            if expert_link and timestamp_span:
                expert_id = expert_link['href'].split('vsinexpertid=')[-1]
                timestamp = timestamp_span.text.strip()
                
                # Create a composite string and hash it for a unique ID
                composite_string = '{}{}{}'.format(expert_id, timestamp, pick)
                unique_id = hashlib.md5(composite_string.encode('utf-8')).hexdigest()

        #print 'ID: {}, {}: {}'.format(unique_id, name, pick)
        print (unique_id, name, pick)