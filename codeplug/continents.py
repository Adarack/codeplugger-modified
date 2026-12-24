"""
Which continent each country is on, for downloading RadioID contacts by continent.

RadioID's user list names a country in words ("United States", "Germany"). The names are matched
loosely: case, punctuation, accents and a leading "the" do not matter, and common other forms are
listed ("Korea, Republic of", "South Korea"). A name that matches nothing is reported, never dropped
in silence, so a missing one can be added here.

North America includes Central America and the Caribbean. Russia and Turkey are in Europe, as in
amateur radio's usual zones; their Asian parts are not split out.
"""

import re
import unicodedata

CONTINENTS = ("North America", "South America", "Europe", "Asia", "Africa", "Oceania")

_NAMES = {
    "North America": """
        United States | USA | United States of America | Canada | Mexico | Greenland | Bermuda
        | Saint Pierre and Miquelon | Guatemala | Belize | Honduras | El Salvador | Nicaragua | Costa Rica | Panama
        | Bahamas | Cuba | Jamaica | Haiti | Dominican Republic | Puerto Rico | US Virgin Islands | U.S. Virgin Islands
        | Virgin Islands (US) | Virgin Islands, U.S. | British Virgin Islands | Virgin Islands (British)
        | Virgin Islands, British | Anguilla | Antigua and Barbuda | Saint Kitts and Nevis | Montserrat
        | Guadeloupe | Dominica | Martinique | Saint Lucia | Saint Vincent and the Grenadines | Barbados | Grenada
        | Trinidad and Tobago | Aruba | Curacao | Bonaire | Sint Maarten | Saint Martin | Saint Barthelemy
        | Cayman Islands | Turks and Caicos Islands | Netherlands Antilles
    """,
    "South America": """
        Argentina | Argentina Republic | Bolivia | Brazil | Chile | Colombia | Ecuador | Guyana | Paraguay | Peru | Suriname | Uruguay
        | Venezuela | French Guiana | Falkland Islands
    """,
    "Europe": """
        Albania | Andorra | Austria | Belarus | Belgium | Bosnia and Herzegovina | Bosnia and Hercegovina | Bulgaria | Croatia | Cyprus
        | Czech Republic | Czechia | Denmark | Estonia | Faroe Islands | Finland | France | Germany | Gibraltar
        | Greece | Guernsey | Hungary | Iceland | Ireland | Isle of Man | Italy | Jersey | Kosovo | Latvia
        | Liechtenstein | Lithuania | Luxembourg | Luxemburg | Malta | Moldova | Monaco | Montenegro | Netherlands | Holland
        | North Macedonia | Macedonia | Norway | Poland | Portugal | Azores | Madeira | Romania | Russia
        | Russian Federation | San Marino | Serbia | Slovakia | Slovak Republic | Slovenia | Spain | Canary Islands
        | Balearic Islands | Sweden | Switzerland | Turkey | Turkiye | Ukraine | United Kingdom | UK | Great Britain
        | England | Scotland | Wales | Northern Ireland | Vatican City | Holy See | Aland Islands | Aaland Islands | Svalbard
        | Corsica | Sardinia | Sicily | Crete
    """,
    "Asia": """
        Afghanistan | Armenia | Azerbaijan | Bahrain | Bangladesh | Bhutan | Brunei | Brunei Darussalam | Cambodia
        | China | Georgia | Hong Kong | India | Indonesia | Iran | Iraq | Israel | Japan | Jordan | Kazakhstan
        | Kuwait | Kyrgyzstan | Laos | Lebanon | Macau | Macao | Malaysia | Maldives | Mongolia | Myanmar | Burma
        | Nepal | Oman | Pakistan | Palestine | Philippines | Qatar | Saudi Arabia | Singapore | South Korea
        | Korea, Republic of | Republic of Korea | Korea | North Korea | Sri Lanka | Syria | Taiwan | Tajikistan
        | Thailand | Timor-Leste | East Timor | Turkmenistan | United Arab Emirates | UAE | Uzbekistan | Vietnam
        | Viet Nam | Yemen
    """,
    "Africa": """
        Algeria | Angola | Benin | Botswana | Burkina Faso | Burundi | Cameroon | Cape Verde | Cabo Verde
        | Central African Republic | Chad | Comoros | Congo | Democratic Republic of the Congo | Djibouti | Egypt
        | Equatorial Guinea | Eritrea | Eswatini | Swaziland | Swasiland | Ethiopia | Gabon | Gambia | Ghana | Guinea
        | Guinea-Bissau | Ivory Coast | Cote d'Ivoire | Kenya | Lesotho | Liberia | Libya | Madagascar | Malawi
        | Mali | Mauritania | Mauretania | Mauritius | Morocco | Mozambique | Namibia | Niger | Nigeria | Reunion | Rwanda
        | Sao Tome and Principe | Senegal | Seychelles | Sierra Leone | Somalia | South Africa | South Sudan
        | Sudan | Tanzania | Togo | Tunisia | Uganda | Zambia | Zimbabwe | Mayotte | Saint Helena | Ascension Island
        | Western Sahara
    """,
    "Oceania": """
        Australia | New Zealand | Fiji | Papua New Guinea | Solomon Islands | Vanuatu | New Caledonia
        | French Polynesia | Samoa | American Samoa | Tonga | Kiribati | Tuvalu | Nauru | Palau | Micronesia
        | Marshall Islands | Guam | Northern Mariana Islands | Cook Islands | Niue | Wallis and Futuna | Norfolk Island
        | Hawaii
    """,
}


def _key(name: str) -> str:
    """'The Bahamas', 'BAHAMAS ' and 'Bahamas.' all give 'bahamas'; accents go too ('Curaçao')."""
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().casefold()
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return re.sub(r"^the ", "", text)


_CONTINENT_OF = {_key(name): continent for continent, names in _NAMES.items()
                 for name in names.split("|") if name.strip()}


def continent_of(country: str) -> str:
    """The continent a country is on, or "" when the name is not known."""
    return _CONTINENT_OF.get(_key(country), "")
