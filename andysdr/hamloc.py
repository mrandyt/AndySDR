"""Where an amateur station is: country from its callsign prefix, distance and bearing from its Maidenhead grid.

The prefix table covers the countries heard most often on FT8 from the UK.  The longest matching prefix wins
(e.g. "VK9N" Norfolk Island before "VK" Australia), and a portable prefix in front ("F/G4ABC") counts.
"""
import re

from .radiosonde import bearing_distance
from .repeaters import locator_to_latlon

_P = """
G,M,2E,2M=England;GD,MD,2D=Isle of Man;GI,MI,2I=Northern Ireland;GJ,MJ,2J=Jersey;GM,MM,2M=Scotland;GU,MU,2U=Guernsey;
GW,MW,2W=Wales;EI,EJ=Ireland;F=France;TK=Corsica;DA,DB,DC,DD,DE,DF,DG,DH,DJ,DK,DL,DM,DN,DO,DP,DQ,DR=Germany;
PA,PB,PC,PD,PE,PF,PG,PH,PI=Netherlands;ON,OO,OP,OQ,OR,OS,OT=Belgium;LX=Luxembourg;HB=Switzerland;HB0=Liechtenstein;
OE=Austria;I,IK,IZ,IU,IW,IN,IQ,IR,IS0,IM0=Italy;IS0,IM0=Sardinia;IT9,IH9=Sicily;EA,EB,EC,ED,EE,EF,EG,EH=Spain;
EA6,EB6,EC6,ED6=Balearic Is;EA8,EB8,EC8,ED8=Canary Is;EA9=Ceuta & Melilla;CT,CQ,CR,CS=Portugal;CT3,CQ3,CR3=Madeira;
CU=Azores;C3=Andorra;3A=Monaco;9H=Malta;SV,SW,SX,SY,SZ,J4=Greece;SV5=Dodecanese;SV9=Crete;5B,C4,H2=Cyprus;
OZ,OU,OV,5P,5Q=Denmark;OX=Greenland;OY=Faroe Is;SM,SA,SB,SC,SD,SE,SF,SG,SH,SI,SJ,SK,SL,7S,8S=Sweden;
LA,LB,LC,LD,LE,LF,LG,LH,LI,LJ,LK,LL,LM,LN=Norway;JW=Svalbard;OH,OF,OG,OI,OJ=Finland;OH0=Aland Is;TF=Iceland;
ES=Estonia;YL=Latvia;LY=Lithuania;SP,SN,SO,SQ,SR,3Z,HF=Poland;OK,OL=Czech Rep;OM=Slovakia;HA,HG=Hungary;
YO,YP,YQ,YR=Romania;LZ=Bulgaria;S5=Slovenia;9A=Croatia;E7=Bosnia;YU,YT=Serbia;4O=Montenegro;Z3=North Macedonia;
ZA=Albania;Z6=Kosovo;ER=Moldova;UR,US,UT,UU,UV,UW,UX,UY,UZ,EM,EN,EO=Ukraine;EU,EV,EW=Belarus;
R,RA,RC,RD,RF,RG,RJ,RK,RL,RM,RN,RO,RQ,RT,RU,RV,RW,RX,RY,RZ,UA,UB,UC,UD,UE,UF,UG,UH,UI=Russia;
R8,R9,R0,RA8,RA9,RA0,RK9,RN9,RU9,RV9,RW9,RX9,RZ9,UA9,UA0,UB9,UC9,UD9,UE9,UF9,UG9,UH9,UI9,UA8,UI8=Asiatic Russia;
UA2,RA2,R2F,RK2,UB2,UI2=Kaliningrad;4L=Georgia;EK=Armenia;4J,4K=Azerbaijan;UN,UP,UQ=Kazakhstan;EX=Kyrgyzstan;
EY=Tajikistan;UK=Uzbekistan;EZ=Turkmenistan;TA,TB,TC,YM=Turkey;4X,4Z=Israel;JY=Jordan;OD=Lebanon;YK=Syria;
YI=Iraq;EP,EQ=Iran;HZ,7Z,8Z=Saudi Arabia;A4=Oman;A6=UAE;A7=Qatar;A9=Bahrain;9K=Kuwait;4W=Timor-Leste;
SU=Egypt;CN=Morocco;7X=Algeria;3V=Tunisia;5A=Libya;ST=Sudan;ET=Ethiopia;5Z=Kenya;5H=Tanzania;5X=Uganda;
ZS,ZR,ZT,ZU=South Africa;V5=Namibia;A2=Botswana;Z2=Zimbabwe;9J=Zambia;C9=Mozambique;5R=Madagascar;3B8=Mauritius;
FR=Reunion;D4=Cape Verde;6W=Senegal;5N=Nigeria;9G=Ghana;TU=Ivory Coast;TR=Gabon;TJ=Cameroon;9Q=DR Congo;
D2=Angola;S7=Seychelles;J2=Djibouti;6O=Somalia;
K,N,W,AA,AB,AC,AD,AE,AF,AG,AI,AJ,AK=USA;KH6,NH6,WH6,AH6=Hawaii;KL,NL,WL,AL=Alaska;KP4,NP4,WP4=Puerto Rico;
VE,VA,VO,VY,CY,CF,CG,CH,CI,CJ,CK,XJ,XK,XL,XM,XN,XO=Canada;XE,XF,4A,6D=Mexico;
CO,CM,CL,T4=Cuba;HI=Dominican Rep;HH=Haiti;6Y=Jamaica;8P=Barbados;9Y=Trinidad;J6=St Lucia;J3=Grenada;V2=Antigua;
PJ2=Curacao;PJ4=Bonaire;P4=Aruba;FG=Guadeloupe;FM=Martinique;VP9=Bermuda;C6=Bahamas;ZF=Cayman Is;
TI,TE=Costa Rica;HP,HO=Panama;YN=Nicaragua;HR=Honduras;TG=Guatemala;YS=El Salvador;V3=Belize;
PY,PP,PQ,PR,PS,PT,PU,PV,PW,PX,ZV,ZW,ZX,ZY,ZZ=Brazil;LU,LO,LP,LQ,LR,LS,LT,LV,LW,AY,AZ,L2,L3,L4,L5,L6,L7,L8,L9=Argentina;
CE,CA,CB,CC,CD,XQ,XR,3G=Chile;CX,CV,CW=Uruguay;ZP=Paraguay;CP=Bolivia;OA,OB,OC,4T=Peru;HC,HD=Ecuador;
HK,HJ,5J,5K=Colombia;YV,YW,YX,YY,4M=Venezuela;8R=Guyana;PZ=Suriname;FY=French Guiana;VP8=Falkland Is;
JA,JE,JF,JG,JH,JI,JJ,JK,JL,JM,JN,JO,JP,JQ,JR,JS,7J,7K,7L,7M,7N,8J,8N=Japan;HL,DS,DT,6K,6L,6M,6N,D7,D8,D9=South Korea;
BY,BA,BD,BG,BH,BI,BJ,BL,BT,BZ=China;BV,BM,BN,BO,BP,BQ,BU,BW,BX=Taiwan;VR=Hong Kong;XX9=Macao;JT=Mongolia;
HS,E2=Thailand;XV,3W=Vietnam;XU=Cambodia;XW=Laos;XZ=Myanmar;9M2,9M4,9W2=West Malaysia;9M6,9M8,9W6,9W8=East Malaysia;
9V=Singapore;YB,YC,YD,YE,YF,YG,YH,7A,7B,7C,7D,7E,7F,7G,7H,7I,8A,8B,8C,8D,8E,8F,8G,8H,8I=Indonesia;
DU,DV,DW,DX,DY,DZ,4D,4E,4F,4G,4H,4I=Philippines;VU,AT,AU,AV,AW,8T,8U,8V,8W,8X,8Y=India;AP,AS,6P,6Q,6R,6S=Pakistan;
4S=Sri Lanka;S2=Bangladesh;9N=Nepal;A5=Bhutan;8Q=Maldives;
VK,AX,VH,VI,VJ,VL,VM,VN,VZ=Australia;ZL,ZK,ZM=New Zealand;KH2=Guam;P2=Papua New Guinea;3D2=Fiji;FK=New Caledonia;
FO=French Polynesia;5W=Samoa;A3=Tonga;H4=Solomon Is;YJ=Vanuatu;KH0=Mariana Is;V7=Marshall Is;T8=Palau
"""

PREFIX = {}
for _grp in _P.replace("\n", "").split(";"):
    if "=" in _grp:
        _keys, _name = _grp.split("=")
        for _k in _keys.split(","):
            PREFIX[_k.strip()] = _name.strip()
_MAXLEN = max(len(k) for k in PREFIX)
_GRID = re.compile(r"^[A-R]{2}[0-9]{2}([A-X]{2})?$")


def country(call):
    """Country of a callsign, or '' if unknown."""
    c = (call or "").upper().strip("<>")
    if not c or c.startswith("<"):
        return ""
    parts = [p for p in c.split("/") if p]
    if len(parts) > 1:                                  # F/G4ABC or G4ABC/P: the prefix part is the shorter one
        cands = [p for p in parts if p not in ("P", "M", "MM", "AM", "QRP", "A")]
        c = min(cands, key=len) if len(cands) > 1 and len(min(cands, key=len)) <= 4 else cands[0]
    for n in range(min(_MAXLEN, len(c)), 0, -1):
        if c[:n] in PREFIX:
            return PREFIX[c[:n]]
    return ""


def place(call, grid, home):
    """{'country', 'km', 'bearing'} for a station; km/bearing only if its grid and our position are known."""
    out = {"country": country(call)}
    g = (grid or "").upper()
    if home and _GRID.match(g):
        ll = locator_to_latlon(g)
        if ll:
            d, b = bearing_distance(home[0], home[1], ll[0], ll[1])
            out["km"], out["bearing"] = round(d), round(b)
    return out
