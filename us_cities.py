"""Cities to search when a scan asks for a whole state.

Indeed's state search does not list every job it has in that state. The same
query pointed at a city returns postings the state search never pages. These
are the cities far enough apart that each one still adds jobs. Suburbs of a
city already listed do not, so they are left out.
"""

from __future__ import annotations

CITY_RADIUS = 25
STATE_RADIUS = 100
NATION_RADIUS = 3000

# State name -> Indeed "City, ST" queries. Keys match the location names in the UI.
STATE_CITIES: dict[str, tuple[str, ...]] = {
    "Alabama": ("Birmingham, AL", "Huntsville, AL", "Montgomery, AL", "Mobile, AL"),
    "Alaska": ("Anchorage, AK", "Fairbanks, AK", "Juneau, AK"),
    "Arizona": ("Phoenix, AZ", "Tucson, AZ", "Flagstaff, AZ", "Yuma, AZ"),
    "Arkansas": ("Little Rock, AR", "Fayetteville, AR", "Fort Smith, AR"),
    "California": (
        "Los Angeles, CA",
        "Irvine, CA",
        "Long Beach, CA",
        "San Diego, CA",
        "San Jose, CA",
        "San Francisco, CA",
        "Oakland, CA",
        "Sacramento, CA",
        "Fresno, CA",
        "Bakersfield, CA",
        "Riverside, CA",
        "Stockton, CA",
        "Salinas, CA",
        "Santa Barbara, CA",
        "Redding, CA",
    ),
    "Colorado": ("Denver, CO", "Colorado Springs, CO", "Aurora, CO", "Fort Collins, CO", "Boulder, CO", "Grand Junction, CO"),
    "Connecticut": ("Hartford, CT", "New Haven, CT", "Stamford, CT", "Bridgeport, CT"),
    "Delaware": ("Wilmington, DE", "Dover, DE"),
    "Florida": (
        "Miami, FL",
        "Fort Lauderdale, FL",
        "West Palm Beach, FL",
        "Orlando, FL",
        "Tampa, FL",
        "St. Petersburg, FL",
        "Jacksonville, FL",
        "Tallahassee, FL",
        "Fort Myers, FL",
        "Sarasota, FL",
        "Pensacola, FL",
        "Gainesville, FL",
    ),
    "Georgia": ("Atlanta, GA", "Augusta, GA", "Savannah, GA", "Columbus, GA", "Macon, GA"),
    "Hawaii": ("Honolulu, HI", "Hilo, HI"),
    "Idaho": ("Boise, ID", "Idaho Falls, ID", "Coeur d'Alene, ID"),
    "Illinois": ("Chicago, IL", "Aurora, IL", "Rockford, IL", "Peoria, IL", "Springfield, IL", "Champaign, IL"),
    "Indiana": ("Indianapolis, IN", "Fort Wayne, IN", "Evansville, IN", "South Bend, IN", "Bloomington, IN"),
    "Iowa": ("Des Moines, IA", "Cedar Rapids, IA", "Davenport, IA", "Iowa City, IA"),
    "Kansas": ("Wichita, KS", "Kansas City, KS", "Overland Park, KS", "Topeka, KS"),
    "Kentucky": ("Louisville, KY", "Lexington, KY", "Bowling Green, KY"),
    "Louisiana": ("New Orleans, LA", "Baton Rouge, LA", "Shreveport, LA", "Lafayette, LA"),
    "Maine": ("Portland, ME", "Bangor, ME", "Augusta, ME"),
    "Maryland": ("Baltimore, MD", "Bethesda, MD", "Frederick, MD", "Annapolis, MD"),
    "Massachusetts": ("Boston, MA", "Cambridge, MA", "Worcester, MA", "Springfield, MA", "Lowell, MA"),
    "Michigan": ("Detroit, MI", "Grand Rapids, MI", "Ann Arbor, MI", "Lansing, MI", "Kalamazoo, MI"),
    "Minnesota": ("Minneapolis, MN", "St. Paul, MN", "Rochester, MN", "Duluth, MN"),
    "Mississippi": ("Jackson, MS", "Gulfport, MS", "Hattiesburg, MS"),
    "Missouri": ("Kansas City, MO", "St. Louis, MO", "Springfield, MO", "Columbia, MO"),
    "Montana": ("Billings, MT", "Missoula, MT", "Great Falls, MT", "Bozeman, MT"),
    "Nebraska": ("Omaha, NE", "Lincoln, NE"),
    "Nevada": ("Las Vegas, NV", "Henderson, NV", "Reno, NV", "Carson City, NV"),
    "New Hampshire": ("Manchester, NH", "Nashua, NH", "Concord, NH"),
    "New Jersey": ("Newark, NJ", "Jersey City, NJ", "Trenton, NJ", "Atlantic City, NJ"),
    "New Mexico": ("Albuquerque, NM", "Santa Fe, NM", "Las Cruces, NM"),
    "New York": ("New York, NY", "Buffalo, NY", "Rochester, NY", "Albany, NY", "Syracuse, NY", "White Plains, NY"),
    "North Carolina": (
        "Charlotte, NC",
        "Raleigh, NC",
        "Durham, NC",
        "Greensboro, NC",
        "Winston-Salem, NC",
        "Fayetteville, NC",
        "Asheville, NC",
        "Wilmington, NC",
    ),
    "North Dakota": ("Fargo, ND", "Bismarck, ND", "Grand Forks, ND"),
    "Ohio": ("Columbus, OH", "Cleveland, OH", "Cincinnati, OH", "Toledo, OH", "Akron, OH", "Dayton, OH"),
    "Oklahoma": ("Oklahoma City, OK", "Tulsa, OK", "Norman, OK"),
    "Oregon": ("Portland, OR", "Salem, OR", "Eugene, OR", "Bend, OR"),
    "Pennsylvania": (
        "Philadelphia, PA",
        "Pittsburgh, PA",
        "Harrisburg, PA",
        "Allentown, PA",
        "Scranton, PA",
        "Erie, PA",
    ),
    "Rhode Island": ("Providence, RI", "Warwick, RI"),
    "South Carolina": ("Columbia, SC", "Charleston, SC", "Greenville, SC", "Myrtle Beach, SC"),
    "South Dakota": ("Sioux Falls, SD", "Rapid City, SD"),
    "Tennessee": ("Nashville, TN", "Memphis, TN", "Knoxville, TN", "Chattanooga, TN"),
    "Texas": (
        "Houston, TX",
        "Dallas, TX",
        "Fort Worth, TX",
        "Austin, TX",
        "San Antonio, TX",
        "El Paso, TX",
        "Lubbock, TX",
        "Corpus Christi, TX",
        "Midland, TX",
        "Amarillo, TX",
        "McAllen, TX",
    ),
    "Utah": ("Salt Lake City, UT", "Provo, UT", "Ogden, UT", "St. George, UT"),
    "Vermont": ("Burlington, VT", "Montpelier, VT"),
    "Virginia": (
        "Virginia Beach, VA",
        "Norfolk, VA",
        "Richmond, VA",
        "Arlington, VA",
        "Alexandria, VA",
        "Roanoke, VA",
        "Charlottesville, VA",
    ),
    "Washington": ("Seattle, WA", "Bellevue, WA", "Tacoma, WA", "Spokane, WA", "Vancouver, WA", "Olympia, WA"),
    "Washington, DC": ("Washington, DC",),
    "West Virginia": ("Charleston, WV", "Huntington, WV", "Morgantown, WV"),
    "Wisconsin": ("Milwaukee, WI", "Madison, WI", "Green Bay, WI", "Appleton, WI"),
    "Wyoming": ("Cheyenne, WY", "Casper, WY"),
}


def search_places(location: str) -> list[tuple[str, int, str]]:
    """Indeed queries for one saved location.

    Each item is (where, radius_miles, label). The label is what gets stored as
    the search location: the state, even when the query was one of its cities.
    """
    name = location.strip()
    lower = name.lower()
    if lower == "remote":
        return [(name, NATION_RADIUS, name)]
    if lower == "united states":
        places = [(name, NATION_RADIUS, name)]
        for state in STATE_CITIES:
            places.extend(_state_places(state))
        return places
    if name in STATE_CITIES:
        return _state_places(name)
    return [(name, STATE_RADIUS, name)]


def _state_places(state: str) -> list[tuple[str, int, str]]:
    places = [(state, STATE_RADIUS, state)]
    places.extend((city, CITY_RADIUS, state) for city in STATE_CITIES[state])
    return places
