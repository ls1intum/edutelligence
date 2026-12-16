import { useEffect } from "react";

const home = "https://ls1intum.github.io/Pyris/";

export default function Home() {
  // Docusaurus handles in-page navigation without fetching the HTML redirect.
  useEffect(() => {
    window.location.replace(home);
  }, []);

  return <a href={home}>Pyris documentation</a>;
}
