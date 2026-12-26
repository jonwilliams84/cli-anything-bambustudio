from setuptools import find_namespace_packages, setup

with open("cli_anything/bambustudio/README.md", encoding="utf-8") as f:
    long_description = f.read()

setup(
    name="cli-anything-bambustudio",
    version="1.1.0",
    description="CLI harness for Bambu Studio - slice project 3MFs with the real slicer and verify colour assignment",
    long_description=long_description,
    long_description_content_type="text/markdown",
    packages=find_namespace_packages(include=["cli_anything.*"]),
    install_requires=[
        "click>=8.0.0",
        "prompt-toolkit>=3.0.0",
        # XML from 3MF archives is parsed with defusedxml (bandit B314/B405).
        "defusedxml>=0.7.1",
        # `inspect sheet` only; imported when that command runs.
        "pillow>=10.1.0",
    ],
    entry_points={
        "console_scripts": [
            "cli-anything-bambustudio=cli_anything.bambustudio.bambustudio_cli:main",
        ],
    },
    package_data={
        "cli_anything.bambustudio": ["skills/*.md", "README.md", "data/*.json", "data/*.ps1"],
    },
    include_package_data=True,
    python_requires=">=3.10",
)
