from setuptools import setup, find_packages

setup(
    name="iba_py",
    version="0.2.0.dev0",
    packages=find_packages(),  # Automatically find all packages (e.g., my_package)
    python_requires=">=3.10",
    install_requires=[],
    dependency_links=[],
    author="ZisIsNotZis",
    author_email="ZisIsNotZis@Gmail.com",
    description="Read and write a tested subset of PDA2 DAT files in Python",
    url="https://github.com/ZisIsNotZis/iba.py",
)
