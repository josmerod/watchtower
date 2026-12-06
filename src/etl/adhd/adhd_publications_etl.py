import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime

import pandas as pd
import requests

from src.etl.base import BaseETL  # BaseETL should handle logger and output_dir
from src.exceptions.base import error_text
from src.models.adhd import ADHDPublication
from src.utils.file_system import write_json_whole

# logging is configured by BaseETL, so specific configuration here might not be needed
# import logging

# logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"


class ADHDPublicationETL(BaseETL):
    def __init__(self, name: str = "adhd_publications", **kwargs):
        super().__init__(name=name, **kwargs)
        # self.base_dir, self.processed_dir, self.json_dir, self.csv_dir are removed
        # os.makedirs for these is also removed, BaseETL handles output_dir

    def extract(self):
        self.logger.info("Starting PubMed data extraction for ADHD publications.")
        search_terms = 'ADHD OR "Attention Deficit Hyperactivity Disorder"'

        esearch_params = {
            "db": "pubmed",
            "term": search_terms,
            "retmax": "10",  # The answer lists ten PMIDs; eFetch below reads the history set through the WebEnv, not this list
            "usehistory": "y",
            "tool": "watchtower",  # NCBI asks every client to name itself; no key is involved
        }

        try:
            self.logger.info(f"Searching PubMed with terms: {search_terms}")
            # fetch_url(): the session of the base class, a 30 s timeout, three attempts on a connection error, and it raises for an error status
            esearch_response = self.fetch_url(ESEARCH_URL, params=esearch_params)
        except requests.exceptions.RequestException as e:
            # Re-raised for BaseETL.run() to retry and to fail the run in this cycle: returned as an empty list,
            # a failed request counted as an empty run (T-214) and only the third cycle in a row failed
            self.logger.error(f"Error during eSearch request: {error_text(e)}")  # the class and the status: the message of a failed request repeats the address (T-410)
            raise

        try:
            esearch_root = ET.fromstring(esearch_response.content)
        except ET.ParseError as e:
            self.logger.error(f"Error parsing eSearch XML response: {e}")
            raise  # an answer the parser cannot read is not a source without papers

        web_env = esearch_root.findtext("WebEnv")
        query_key = esearch_root.findtext("QueryKey")
        pmids = [id_elem.text for id_elem in esearch_root.findall(".//IdList/Id")]

        if not pmids or not web_env or not query_key:
            self.logger.warning("No PMIDs found or WebEnv/QueryKey missing from eSearch response.")
            return []

        self.logger.info(f"PubMed counts {esearch_root.findtext('Count') or '?'} matches; {len(pmids)} PMIDs are in the answer. Fetching the history set...")

        efetch_params = {
            "db": "pubmed",
            "WebEnv": web_env,
            "query_key": query_key,
            "rettype": "abstract",
            "retmode": "xml",
            "tool": "watchtower",
        }

        try:
            efetch_response = self.fetch_url(EFETCH_URL, params=efetch_params)
        except requests.exceptions.RequestException as e:
            self.logger.error(f"Error during eFetch request: {error_text(e)}")  # as above: never the address (T-410)
            raise

        try:
            efetch_root = ET.fromstring(efetch_response.content)
        except ET.ParseError as e:
            self.logger.error(f"Error parsing eFetch XML response: {e}")
            raise

        articles = []
        for article_elem in efetch_root.findall(".//PubmedArticle"):
            try:
                title = article_elem.findtext(".//ArticleTitle")

                abstract_parts = []
                for abst_text_elem in article_elem.findall(".//Abstract/AbstractText"):
                    if abst_text_elem.text:
                        label = abst_text_elem.get("Label")
                        if label:
                            abstract_parts.append(f"{label}: {abst_text_elem.text}")
                        else:
                            abstract_parts.append(abst_text_elem.text)
                abstract = " ".join(abstract_parts) if abstract_parts else None

                authors = []
                for author_elem in article_elem.findall(".//AuthorList/Author"):
                    last_name = author_elem.findtext("LastName")
                    fore_name = author_elem.findtext("ForeName")
                    collective_name = author_elem.findtext("CollectiveName")
                    if collective_name:
                        authors.append(collective_name)
                    elif last_name and fore_name:
                        authors.append(f"{fore_name} {last_name}")
                    elif last_name:
                        authors.append(last_name)
                    elif fore_name:
                        authors.append(fore_name)

                pub_date_elem = article_elem.find(".//PubDate")
                pub_date = ""
                published_at = None
                if pub_date_elem is not None:
                    year = pub_date_elem.findtext("Year")
                    month = pub_date_elem.findtext("Month")
                    day = pub_date_elem.findtext("Day")
                    medline_date = pub_date_elem.findtext("MedlineDate")
                    # Preserve original format for publication_date
                    if year and month and day:
                        pub_date = f"{year}-{month}-{day}"
                    elif year and month:
                        pub_date = f"{year}-{month}"
                    elif year:
                        pub_date = year
                    elif medline_date:
                        pub_date = medline_date

                    # Normalize to ISO date string for published_at
                    try:
                        if year and month and day:
                            dt = datetime.strptime(f"{day} {month} {year}", "%d %b %Y")
                            published_at = dt.strftime("%Y-%m-%d")
                        elif year and month:
                            dt = datetime.strptime(f"01 {month} {year}", "%d %b %Y")
                            published_at = dt.strftime("%Y-%m-%d")
                        elif year:
                            published_at = f"{year}-01-01"
                        elif medline_date:
                            # Try to extract a year from MedlineDate (e.g. "2025 Jan-Mar")
                            year_match = re.search(r"(\d{4})", medline_date)
                            if year_match:
                                published_at = f"{year_match.group(1)}-01-01"
                    except ValueError:
                        self.logger.warning(f"Could not parse pub date: year={year}, month={month}, day={day}")

                journal_title = article_elem.findtext(".//Journal/Title")

                doi = None
                for article_id_elem in article_elem.findall(".//PubmedData/ArticleIdList/ArticleId"):
                    if article_id_elem.get("IdType") == "doi":
                        doi = article_id_elem.text
                        break

                pmid_elem = article_elem.find(".//PMID")
                pmid = pmid_elem.text if pmid_elem is not None else None
                url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else None

                articles.append(
                    {
                        "title": title,
                        "authors": authors,
                        "publication_date": pub_date,
                        "published_at": published_at,
                        "abstract": abstract,
                        "doi": doi,
                        "url": url,
                        "source": "PubMed",
                        "journal_title": journal_title,
                        "pmid": pmid,
                    }
                )
            except Exception as e:
                self.logger.error(f"Error parsing article: {e}", exc_info=True)
                # Continue parsing other articles

        self.logger.info(f"Successfully extracted {len(articles)} articles.")
        return articles

    def transform(self, data: list[dict]) -> list[ADHDPublication]:
        self.logger.info(f"Starting transformation for {len(data)} articles.")
        transformed_publications = []
        for paper_data in data:
            try:
                authors_list = paper_data.get("authors", [])
                if not isinstance(authors_list, list) or not all(isinstance(author, str) for author in authors_list):
                    self.logger.warning(f"Authors format incorrect for paper, using default: {paper_data.get('title')}")
                    authors_list = ["Unknown Author"]

                publication_date_str = paper_data.get("publication_date", "")
                if not isinstance(publication_date_str, str):
                    publication_date_str = str(publication_date_str) if publication_date_str is not None else None

                url = paper_data.get("url")
                if not url and paper_data.get("pmid"):
                    url = f"https://pubmed.ncbi.nlm.nih.gov/{paper_data.get('pmid')}/"

                publication = ADHDPublication(
                    title=paper_data.get("title", "No Title Provided"),
                    authors=authors_list,
                    publication_date=publication_date_str,
                    published_at=paper_data.get("published_at"),
                    abstract=paper_data.get("abstract"),
                    doi=paper_data.get("doi"),
                    url=url,
                    source="PubMed",
                )
                transformed_publications.append(publication)
            except Exception as e:
                self.logger.error(
                    f"Error transforming article titled '{paper_data.get('title')}': {e}",
                    exc_info=True,
                )

        self.logger.info(f"Successfully transformed {len(transformed_publications)} articles.")
        return transformed_publications

    def load(self, data: list[ADHDPublication]):
        if not data:
            self.logger.warning("No data provided to load method.")
            return

        json_dir = os.path.join(self.output_dir, "json")
        csv_dir = os.path.join(self.output_dir, "csv")
        os.makedirs(json_dir, exist_ok=True)
        os.makedirs(csv_dir, exist_ok=True)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        papers_dict_list = [paper.model_dump() for paper in data]

        # JSON Saving. Both blocks log a failed write and raise it: BaseETL.run() retries the stage and records a
        # failed run when it persists. Logged and swallowed, as until T-359, a failed write ended as a successful run.
        try:
            json_file_path = os.path.join(json_dir, f"papers_{timestamp}.json")
            write_json_whole(json_file_path, papers_dict_list)
            self.logger.info(f"Successfully saved {len(papers_dict_list)} papers to {json_file_path}")

            latest_json_file_path = os.path.join(json_dir, "latest_papers.json")
            write_json_whole(latest_json_file_path, papers_dict_list)
            self.logger.info(f"Successfully updated latest_papers.json at {latest_json_file_path}")
        except OSError as e:
            self.logger.error(f"Error saving JSON file: {e}")
            raise
        except Exception as e:
            self.logger.error(f"An unexpected error occurred during JSON saving: {e}")
            raise

        # CSV Saving
        try:
            df = pd.DataFrame(papers_dict_list)
            if "authors" in df.columns:
                df["authors"] = df["authors"].apply(lambda x: ", ".join(x) if isinstance(x, list) else x)

            csv_file_path = os.path.join(csv_dir, f"papers_{timestamp}.csv")
            df.to_csv(csv_file_path, index=False, encoding="utf-8")
            self.logger.info(f"Successfully saved {len(df)} papers to {csv_file_path}")

            latest_csv_file_path = os.path.join(csv_dir, "latest_papers.csv")
            df.to_csv(latest_csv_file_path, index=False, encoding="utf-8")
            self.logger.info(f"Successfully updated latest_papers.csv at {latest_csv_file_path}")
        # pandas 3.x removed errors.PandasError; to_csv failures surface as
        # OSError/ValueError, both logged and raised here (anything else by the clause below)
        except (OSError, ValueError) as e:
            self.logger.error(f"Error saving CSV file: {e}")
            raise
        except Exception as e:
            self.logger.error(f"An unexpected error occurred during CSV saving: {e}")
            raise

        self.logger.info(f"Load process completed for {len(data)} papers. Latest files are at: {latest_json_file_path} and {latest_csv_file_path}")


if __name__ == "__main__":
    etl = ADHDPublicationETL()
    etl.run()
